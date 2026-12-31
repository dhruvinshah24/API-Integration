"""Offline provider attribution, dispatch and independent work limits."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import PhpAstScannerResult
from app.services.analysis import LaravelAdapter
from app.services.analysis.batches import scan_repository
from app.services.analysis.composer_inspector import inspect_composer_manifest
from app.services.analysis.config_inspector import inspect_static_config_files
from app.services.analysis.provider_dispatch import DispatchIndex
from evaluation.enterprise import measure as api
from tests.unit.test_gap_matcher_audit_regressions import _assert_provenance, _match
from tests.unit.test_phase4_1_gap_matrix import _make_base_spec

REGISTRY = r"""<?php
namespace Sample;
use Illuminate\Support\ServiceProvider;
interface Contract { public function send(); }
class Registry {
    public function __construct(private string $key, private string $handler='') {}
    public static function make($key){return new self($key);}
    public function handler($type){$this->handler=$type;return $this;}
    public function register(){
        $map=config('tools.backends');
        $map[$this->key]=['handler'=>$this->handler];
        config(['tools.backends'=>$map]);
    }
}
class Select {
    public function transport(): Contract {
        $type=config('tools.backends.'.$this->driver.'.handler');
        $service=new $type($this);
        return $service;
    }
}
class Shared {
    protected Select $account;
    public function run(){ $this->account->transport()->send(); }
}
class Registration extends ServiceProvider {
    public function boot(){ $this->first(); $this->second(); }
    private function first(){ Registry::make(Hetzner::id())->handler(Hetzner::class)->register(); }
    private function second(){ Registry::make(Proxmox::id())->handler(Proxmox::class)->register(); }
}
"""
CLIENT = r"""<?php
namespace Sample;
use Illuminate\Support\Facades\Http;
class Hetzner implements Contract {
    private string $url='https://api.demopay.test/v1';
    public static function id(){return 'one';}
    public function send(){
        $r=Http::withToken($this->key)->post($this->url.'/payments',['name'=>$this->name]);
        if ($r->status()!=201){$this->fail($r);}
        return $r->json()['record']['id'];
    }
    private function fail($response){
        throw new ProviderFailure($response->json('error')['message']);
    }
}
"""


@pytest.fixture(scope="module")
def parsed(tmp_path_factory: pytest.TempPathFactory) -> PhpAstScannerResult:
    root = tmp_path_factory.mktemp("provider")
    peer = (
        CLIENT.replace("Hetzner", "Proxmox")
        .replace("'one'", "'two'")
        .replace("api.demopay", "other")
        .replace("'name'", "'alias'")
        .replace("201", "202")
    )
    extra = "".join(
        f"public function extra{i}(){{ Http::withToken($this->key)->get($this->url.'/regions');"
        " $this->$dynamic(); }"
        for i in range(14)
    )
    files = {
        "Registry": REGISTRY,
        "Hetzner": CLIENT,
        "Proxmox": peer,
        "DigitalOcean": peer.replace("Proxmox", "DigitalOcean")
        .replace("other.test", "third.test")
        .replace("/payments", "/nodes")
        .rstrip()[:-1]
        + extra
        + "}",
        "Wrong": (REGISTRY + CLIENT[5:])
        .replace("namespace Sample;", "namespace Wrong;")
        .replace("tools.backends.", "other.")
        .replace("tools.backends", "wrong.backends"),
        "Duplicate": (
            REGISTRY
            + CLIENT[5:]
            + peer[5:]
            .replace("use Illuminate\\Support\\Facades\\Http;", "")
            .replace("'two'", "'one'")
        )
        .replace("namespace Sample;", "namespace Duplicate;")
        .replace("tools.backends", "duplicates.backends"),
    }
    manifest = {}
    for name, code in files.items():
        path = root / (name + ".php")
        path.write_bytes(code.encode())
        manifest[path.name] = sha256(path.read_bytes()).hexdigest()
    conf = Settings(_env_file=None, storage_root=root.parent)
    with api.mounted(root, conf) as runner:
        ast = scan_repository(
            runner,
            conf,
            case_id=uuid4(),
            root=root,
            manifest=manifest,
            target="8.3",
            job_id=uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *_: None,
        )
    assert (
        not ast.truncated
        and len(ast.files) == len(files)
        and not any(f.parse_errors for f in ast.files)
    )
    return ast


def test_registry(parsed: PhpAstScannerResult) -> None:
    index = DispatchIndex(parsed)
    for namespace, expected in [
        ("Sample", "tools.backends.one.handler"),
        ("Wrong", "prefix differ"),
        ("Duplicate", "Duplicate"),
    ]:
        branch = index.branch(namespace + r"\Hetzner::send")
        assert branch and branch.binding_trace and expected in branch.binding_trace, branch
    assert index.branch(r"Sample\DigitalOcean::send") is None


def test_isolation(parsed: PhpAstScannerResult, tmp_path: Path) -> None:
    spec = _make_base_spec(
        str(uuid4()),
        endpoints=[
            {
                "method": "POST",
                "path": "/payments",
                "confidence": "documented",
                "responses": [{"status_code": "201"}, {"status_code": "422"}],
            }
        ],
    )
    repo = str(uuid4())
    composer = inspect_composer_manifest(tmp_path, repo_source_id=repo, evidence_prefix=".")
    config = inspect_static_config_files(tmp_path, included_paths=[], repo_source_id=repo)
    baseline = None
    for peers in [
        [],
        ["Proxmox"],
        ["DigitalOcean"],
        ["DigitalOcean", "Proxmox"],
        ["Proxmox", "DigitalOcean"],
        [],
        ["Proxmox"],
    ]:
        files = [
            next(f for f in parsed.files if f.relative_path == name + ".php")
            for name in peers + ["Registry", "Hetzner"]
        ]
        ast = parsed.model_copy(update={"files": files, "scanned_files_count": len(files)})
        adapter = LaravelAdapter()
        adapter.provider_unit_limit = 4
        cap = adapter.build_capability_map(
            repo_source_id=repo,
            snapshot_hash="b" * 64,
            total_files_in_archive=len(files),
            excluded_files_count=0,
            ast_result=ast,
            composer=composer,
            config_result=config,
        )
        matrix = _match(spec, cap, rules_version="gap-rules-1.16")
        _assert_provenance(matrix, spec, cap, {spec.base_urls[0].evidence[0].source_id})
        assert all(e.file_path == "Hetzner.php" for row in matrix.items for e in row.code_evidence)
        assert any("Bearer" in row.explanation for row in matrix.items)
        assert any("record.id" in row.explanation for row in matrix.items)
        assert not any(row.status == "already_implemented" for row in matrix.items)
        result = [
            (
                r.requirement_id,
                r.explanation,
                r.status,
                r.confidence,
                r.recommended_next_action,
                r.uncertainty_notes,
                r.code_evidence,
            )
            for r in matrix.items
        ]
        if baseline is None:
            baseline = result
        assert baseline == result
        if "DigitalOcean" in peers:
            assert any(
                b.owner.endswith("DigitalOcean") and b.exhausted
                for b in cap.coverage.provider_budgets
            )
        target = next(b for b in cap.coverage.provider_budgets if b.owner.endswith("Hetzner"))
        assert not target.exhausted
        assert target.units <= target.limit
        if "DigitalOcean" in peers:
            # Exhaustion on the provider selected by a different contract blocks it.
            other = spec.model_copy(deep=True)
            other.base_urls[0].url = "https://third.test/v1"
            other.endpoints[0].path = "/nodes"
            assert all(
                r.status == "undetermined"
                for r in _match(other, cap, rules_version="gap-rules-1.16").items
            )
        target.exhausted.append("flow at Hetzner.php:8")
        blocked = _match(spec, cap, rules_version="gap-rules-1.16")
        assert all(row.status == "undetermined" for row in blocked.items)


@pytest.mark.parametrize("status", [400, 503])
@pytest.mark.parametrize(
    ("body", "missing"),
    [
        ('{"error":{"message":"bad","code":"denied"}}', set()),
        ("{}", {"error.message", "error.code"}),
        ('{"error":{"message":"bad"}}', {"error.code"}),
        ('{"error":{"code":"denied"}}', {"error.message"}),
        ('{"error":', {"error.message", "error.code"}),
        ("unavailable", {"error.message", "error.code"}),
    ],
)
def test_guard_against_fake_bodies(
    parsed: PhpAstScannerResult, status: int, body: str, missing: set[str]
) -> None:
    """Compare synthetic HTTP bodies to extracted guard facts. Never run PHP."""
    import httpx

    calls = next(f.method_calls for f in parsed.files if f.relative_path == "Hetzner.php")
    guard = next(c.outbound.flow.guard_info for c in calls if c.outbound and c.outbound.flow)
    assert guard and guard.success_status == 201 and guard.failure == "throw"
    assert guard.exception == "ProviderFailure" and guard.fields == ["error.message"]
    response = httpx.Response(status, content=body)
    assert response.status_code != guard.success_status
    try:
        fields = {"error." + k for k in response.json().get("error", {})}
    except json.JSONDecodeError:
        fields = set()
    assert {"error.code", "error.message"} - fields == missing
    assert bool(set(guard.fields) - fields) == ("error.message" in missing)
