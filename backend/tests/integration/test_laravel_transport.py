"""Offline Laravel receiver and callback integration controls."""

import hashlib
import io
import zipfile
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.services.analysis.batches import scan_repository
from app.services.analysis.laravel_bindings import LaravelBindings
from app.worker.handlers.analyse_repo import (
    attach_index,
    inspect_composer_manifest,
    inspect_repo_zip_bytes,
    select_framework_adapter,
)
from evaluation.enterprise.measure import mounted

PHP = r"""<?php
namespace Depot;
use Illuminate\Http\Client\{Factory as Network, PendingRequest as Pending};
use Illuminate\Support\ServiceProvider;
interface Gateway { public function read(); }
interface Envelope { public function via(callable $task); }
final class Proxy implements Envelope {
    public function via(callable $task) {
        if (!allowed()) throw new \RuntimeException();
        try { $reply=$task(); } catch (\Throwable $e) { throw $e; }
        return $reply;
    }
    public function stash(callable $task) { return $task; }
}
final class Rates implements Gateway {
    public function __construct(private readonly Network $net) {}
    private function build(): Pending {
        return $this->net->acceptJson()->timeout(5)->retry(1,0,throw:false);
    }
    public function direct(){return $this->net->get('https://rates.test/list',['region'=>'us']);}
    public function helper(){return $this->build()->get('https://rates.test/list',['region'=>'us']);}
    public function wrapped(){return app(Proxy::class)->via(fn()=>$this->net->get('https://rates.test/list',['region'=>'us']));}
    public function read(){
        $this->$unrelated();
        return app(Proxy::class)->via(
            fn()=>$this->build()->get('https://rates.test/list',['region'=>'us'])
        );
    }
    public function viaContract(){
        return app(Envelope::class)->via(fn()=> $this->build()->get('https://rates.test/register'));
    }
    public function stored(){return app(Proxy::class)->stash(fn()=>$this->build()->get('https://rates.test/unused'));}
    public function method(Network $net){return $net->get('https://rates.test/method');}
    public function container(){return app(Network::class)->get('https://rates.test/container');}
    public function replaced(Network $net){$net=other();return $net->get('https://rates.test/wrong');}
    private function unknown(): Pending {return other()->acceptJson();}
    private function mutation(): Pending {return $this->net->retry(2,0,fn()=>true);}
    public function invalid(){return $this->unknown()->get('https://rates.test/wrong');}
    public function mutable(){return $this->mutation()->get('https://rates.test/wrong');}
}
class PriceController {public function probe(){return app(Rates::class)->read();}}
class CollectCommand {public function handle(Gateway $client){return $client->read();}}
class Boot extends ServiceProvider {
 public function register() { $this->app->bind(Gateway::class, Rates::class);
    $this->app->singleton(Envelope::class,Proxy::class);
 }
}
class Cache {
 public function request(): Pending {return cache();}
 public function fetch(){return $this->request()->get('https://rates.test/wrong');}
}
"""


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    root = tmp_path_factory.mktemp("m2")
    s = Settings(_env_file=None)
    repo = str(uuid4())
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as w:
        w.writestr("app/Transport.php", PHP)
        w.writestr(
            "tests/FakeTest.php", PHP.replace("Depot", "Fake").replace("rates.test", "fake.test")
        )
        w.writestr("composer.json", '{"require":{"laravel/framework":"^11.0"}}')
    ins = inspect_repo_zip_bytes(
        stream.getvalue(),
        max_archive_bytes=s.max_repo_upload_bytes,
        max_archive_entries=s.max_repo_archive_entries,
        max_extracted_files=s.max_repo_extracted_files,
        max_single_file_bytes=s.max_repo_single_file_bytes,
        max_total_uncompressed_bytes=s.max_repo_total_uncompressed_bytes,
        max_dir_depth=s.max_repo_dir_depth,
        extract_dir=root,
    )
    comp = inspect_composer_manifest(root, repo_source_id=repo, evidence_prefix=".")
    with mounted(root, s) as r:
        ast = scan_repository(
            r,
            s,
            case_id=uuid4(),
            root=root,
            manifest={i.relative_path: i.sha256 for i in ins.included_files},
            target="8.4",
            job_id=uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *a: None,
        )

    ad = select_framework_adapter(ast_result=ast, composer=comp, config_result=None)
    cap = ad.build_capability_map(
        ast_result=ast,
        composer=comp,
        config_result=None,
        repo_source_id=repo,
        snapshot_hash=hashlib.sha256(stream.getvalue()).hexdigest(),
        total_files_in_archive=3,
        excluded_files_count=len(ins.excluded_files),
    )
    attach_index(cap, ast, ins)

    return ast, cap


def test_one_site_per_send(data):
    _, cap = data
    hits = [
        c for c in cap.external_http_clients if c.target_url_or_expr == "https://rates.test/list"
    ]
    assert len(hits) == len({c.call_site_id for c in hits}) == 4
    for c in hits:
        assert c.http_method == "GET" and c.payload_fields == ["region"]
        assert c.receiver_identity == r"Illuminate\Http\Client\Factory"
        if c.transport_proof.helper:
            assert c.transport_proof.attempts == 1 and c.transport_proof.helper == "build"
    assert {c.transport_proof.via for c in cap.external_http_clients} == {
        "property",
        "parameter",
        "container",
    }


def test_independent_entries_and_callback(data):
    _, cap = data
    client = next(c for c in cap.external_http_clients if "::read:" in c.caller_symbol)
    assert {path[0].source for path in client.transport_proof.entries} == {
        r"Depot\PriceController::probe",
        r"Depot\CollectCommand::handle",
    }
    assert client.callable_reachability == "conditional"
    link = next(x for x in cap.repository_index.callback_links if x.site.caller == "read")
    assert link.invocation.exit_lines and link.invocation.return_reference
    assert any(x.symbol_name.endswith("::via") for x in client.invocation_evidence)


def test_untrusted_and_delayed(data):
    _, cap = data
    assert not any(
        "wrong" in c.target_url_or_expr or "fake.test" in c.target_url_or_expr
        for c in cap.external_http_clients
    )
    unused = next(c for c in cap.external_http_clients if c.target_url_or_expr.endswith("unused"))
    assert unused.callable_reachability and not unused.invocation_evidence


@pytest.mark.parametrize("alternate", [None, r"Depot\Different"])
def test_contextual_or_duplicate_binding(data, alternate):
    scan = data[0].model_copy(deep=True)
    source = next(f for f in scan.files if f.relative_path.startswith("app/"))
    binding = next(c for c in source.method_calls if c.registration)
    source.method_calls.append(
        binding.model_copy(update={"registration": (binding.registration[0], alternate)})
    )
    resolver = LaravelBindings(scan)
    assert not resolver.concrete(source.relative_path, r"Depot\Gateway")
    assert resolver.warnings


def test_interface_wrapper_and_fallback(data):
    from app.services.analysis.call_resolution import resolve_callbacks

    scan, cap = data
    edge = next(x for x in cap.repository_index.callback_links if x.site.caller == "viaContract")
    assert edge.invocation.owner == r"Depot\Proxy"
    assert edge.site.receiver == r"Depot\Envelope"
    assert edge.invocation.exit_lines
    assert edge.invocation.return_reference
    clone = scan.model_copy(deep=True)
    source = next(f for f in clone.files if f.relative_path.startswith("app/"))
    binding = next(
        c for c in source.method_calls if c.registration and c.registration[0].endswith("Envelope")
    )
    source.method_calls.append(binding)
    bindings = LaravelBindings(clone)
    links = resolve_callbacks(clone, set(clone._snapshot), [], bindings)
    edge = next(x for x in links if x.site.caller == "viaContract")
    assert edge.status == "unresolved" and not edge.invocation
    assert bindings.warnings
