from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import (
    PhpAstScannerResult,
    RepositoryIndex,
    RequestObservation,
)
from app.services.analysis import batches
from app.services.analysis.ast_runner import AstRunnerValidationError
from app.services.analysis.provider_flow import resolve_providers
from app.services.analysis.site_evidence import collect_sites
from tests.fixtures_typed import sparse


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def source() -> dict[str, bytes]:
    return {
        "Factory.php": rb"""<?php namespace Example;
use Illuminate\Support\Facades\Http;
class Factory {
    function boot(){
        Http::macro('Carrier',function(string $base, ?string $key=null){
            if($key){return Http::acceptJson()
                ->withHeaders(['Authorization'=>"Bearer $key"])->baseUrl($base);}
            else{return Http::acceptJson()->baseUrl($base);}
        });
    }
}""",
        "helpers.php": rb"""<?php
use Example\Account;
use Illuminate\Support\Facades\Http;
function relay(Account $src,string $path,string $verb='get',?array $data=null,int $timeout=1){
    $http=$src->guest?Http::Carrier($src->origin):Http::Carrier($src->origin,issueToken($src));
    return $http->$verb($path,$data);
}
function slug($v){return trim($v);}
""",
        "Account.php": rb"""<?php namespace Example;
class Account {
    function eligible(){return !$this->guest && $this->active;}
}""",
        "Booking.php": rb"""<?php namespace Queue;
use Example\Account;
class Booking {
    public static function start(){ if (ready()){self::dispatch();} }
    public function handle(){
        $source=$this->source;
        if(!$source instanceof Account || !$source->eligible()){return;}
        $code=slug($this->code);
        $this->send($source,$code);
    }
    private function choose(){if($this->rush){return 1;} return 2;}
    private function send(Account $source,$code){
        relay($source,"groups/{$code}/orders",'post',['k'=>$this->choose()],timeout:12);
    }
}""",
        "Order.php": rb"""<?php namespace Example;
use Queue\Booking;
class Order {
    function booted(){static::updated(function(){Booking::start();});}
}""",
    }


def observe(files: dict[str, bytes], stale: bool=False) -> RequestObservation:
    hashes = {k: digest(v) for k, v in files.items()}
    if stale:
        hashes["Factory.php"] = "0" * 64
    sites = collect_sites(files, hashes, "fixture")
    idx = sparse(RepositoryIndex,
        files=[SimpleNamespace(path=k, sha256=v) for k, v in hashes.items()], observations=sites
    )
    resolve_providers(idx, files, "fixture")
    return next(x for x in sites if x.method == "POST")


def test_provider_branch_callback_model_and_path_are_advisory() -> None:
    site = observe(source())
    assert not site.origin
    assert any("Payload field k calls choose() with 2 return" in v.summary for v in site.flow)
    text = " ".join(v.summary for v in site.flow)
    assert "Account.origin" in text and "Bearer" in text
    assert "updated callback" in text and "self-dispatch" in text
    assert "excludes guest=true" in text and "slug()" in text
    assert {v.ref.file_path for v in site.flow} == set(source())


@pytest.mark.parametrize("problem", ["moved", "duplicate", "fake", "stale", "foreign", "alternate"])
def test_no_untrusted_origin(problem: str) -> None:
    files = source()
    if problem == "moved":
        files["tests/Factory.php"] = files.pop("Factory.php")
    elif problem == "duplicate":
        files["Other.php"] = files["Factory.php"]
    elif problem == "fake":
        files["Factory.php"] += b"\nHttp::fake();"
    elif problem == "foreign":
        files["Factory.php"] = files["Factory.php"].replace(
            rb"Illuminate\Support", rb"Foreign\Support"
        )
    elif problem == "alternate":
        files["helpers.php"] = files["helpers.php"].replace(b"$src->origin,", b"$src->other,")
    site = observe(files, problem == "stale")
    assert not site.origin and not any(v.kind == "origin" for v in site.flow)


@pytest.mark.parametrize(
    "file,old,new",
    [
        ("Account.php", b"!$this->guest", b"$this->guest"),
        ("Account.php", b"$this->active", b"$this->active || $this->override"),
        ("Booking.php", b"if(!$source", b"if($this->strict) if(!$source"),
        ("Booking.php", b"$code=slug", b"$source=other();$code=slug"),
        ("Booking.php", b"return;", b"logOnly();"),
        ("Booking.php", b"$this->send($source", b"$this->send($other"),
    ],
)
def test_unproven_eligibility_is_not_transferred(file: str, old: bytes, new: bytes) -> None:
    files = source()
    files[file] = files[file].replace(old, new)
    assert not any("excludes" in v.summary for v in observe(files).flow)


def scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> PhpAstScannerResult:
    monkeypatch.setattr(batches, "BATCH_SIZE", 1)
    files = {
        "first.php": b"<?php function ok(){}",
        "late.php": b"<?php echo 1;",
        "tests/Dummy.php": b"<?php echo 2;",
        "zz.php": b"<?php function broken(",
    }
    manifest = {n: digest(v) for n, v in files.items()}
    for name, v in files.items():
        file = tmp_path / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(v)
    if mode == "tamper":
        (tmp_path / "late.php").write_bytes(b"<?php echo 3;")

    class Runner:
        def run_scan(self, **kw: object) -> PhpAstScannerResult:
            raise AssertionError("Expected batch scanning")

        def scan_batch(self, **kw: Any) -> PhpAstScannerResult:
            name = next(iter(kw["allowed_relative_paths"]))
            return PhpAstScannerResult(
                ast_schema_version="1",
                php_runtime_version="8.3",
                nikic_version="5",
                target_php_version="8.3",
                scanned_files_count=1,
                total_records_count=60,
                files=[
                    {"relative_path": "bad.php" if mode == "substitute" else name, "line_count": 1}
                ],
            )

    return batches.scan_repository(
        Runner(),
        Settings(_env_file=None, storage_root=tmp_path, max_ast_records_total=100),
        case_id=uuid4(),
        root=tmp_path,
        manifest=manifest,
        target="8.3",
        job_id=uuid4(),
        attempt=1,
        check=lambda: None,
        progress=lambda *_: None,
    )


def test_scan_keeps_all_structural_results_without_granting_full_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = scan(tmp_path, monkeypatch, "ok")
    assert result.truncated and result.total_records_count == 60 and not result._snapshot
    assert len(result._survey) == 4 and result._survey["zz.php"] == "syntax_unresolved"
    assert set(result._review_snapshot) == {"first.php", "late.php"}
    assert "<?php" not in result.model_dump_json()


@pytest.mark.parametrize("mode", ["tamper", "substitute"])
def test_untrusted_batch_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    with pytest.raises(AstRunnerValidationError):
        scan(tmp_path, monkeypatch, mode)


def test_survey_retains_model_checked_by_queue_when_budget_is_tight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.analysis import structural_scan

    files = {
        "AA.php": b"<?php class AA {function ordinary(){return 3;}}",
        "Queue.php": b"<?php if($src instanceof Zone){ Task::dispatch($src); }",
        "Zone.php": b"<?php class Zone {function live(){return $this->enabled;}}",
    }
    for k, v in files.items():
        (tmp_path / k).write_bytes(v)
    monkeypatch.setattr(structural_scan, "_MAX_FILES", 2)
    result = sparse(PhpAstScannerResult, _survey={}, files=[], truncation_reasons=[])
    structural_scan.survey(
        result,
        tmp_path,
        {k: digest(v) for k, v in files.items()},
        sorted(files),
        500,
        1500,
        lambda: None,
    )
    assert set(result._review_snapshot) == {"Queue.php", "Zone.php"}
    assert len(result._survey) == 3 and not result._snapshot and result.truncated


def test_swapped_credential_branch_does_not_get_guard_guidance() -> None:
    files = source()
    files["helpers.php"] = files["helpers.php"].replace(
        b"($src->origin):Http::Carrier($src->origin,issueToken($src))",
        b"($src->origin,issueToken($src)):Http::Carrier($src->origin)",
    )
    site = observe(files)
    assert any(v.kind == "origin" for v in site.flow)
    assert not any("excludes guest" in v.summary for v in site.flow)
