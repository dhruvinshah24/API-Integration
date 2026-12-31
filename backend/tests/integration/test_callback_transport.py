"""Independent callback controls. Parse PHP in isolation, never execute fixture code."""
from __future__ import annotations

import hashlib
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import CallbackLink, PhpAstScannerResult
from app.services.analysis.batches import scan_repository
from app.services.analysis.call_resolution import resolve_callbacks
from evaluation.enterprise.measure import mounted
from tests.fixtures_typed import required


@pytest.fixture(scope="module")
def scan(tmp_path_factory: pytest.TempPathFactory) -> PhpAstScannerResult:
    root = tmp_path_factory.mktemp("callbacks")
    (root / "Gate.php").write_text(r"""<?php
namespace Desk;
final class Gate {
 public function wrap(string $tag, callable $job) {
    \Illuminate\Support\Facades\DB::transaction(function(){ return 7; });
    if (allowed()) { return $job(); }
 }
 public function hold(callable $job){return $job;}
 public function twice(callable $job){if (allowed()) { $job(); $job(); }}
 public function change(callable $job){$job=other(); return $job();}
}
final class Handler {
 public function __invoke(){return 1;}
 public static function send(){return 1;}
 private static function hidden(){return 1;}
}
""")
    (root / "Client.php").write_text(r"""<?php
namespace Desk;
use Desk\Gate as Runner;
class Client {
 public function arrow(){
    $q=['k'=>12];
    return app(Runner::class)->wrap(job: fn()=> $this->request($q), tag:'a');
 }
 public function explicit($x){
    $f=static function() use ($x) {return $x;};
    $x=9;
    return $f();
 }
 public function reference($x){$f=function() use (&$x){return ++$x;};return $f();}
 public function unused(){return fn()=>1;}
 public function stored(){return (new Runner)->hold(fn()=>1);}
 public function repeated(){return (new Runner)->twice(fn()=>1);}
 public function changed(){return (new Runner)->change(fn()=>1);}
 public function pair(){return (new Runner)->wrap('tag',[Handler::class,'send']);}
 public function first(){return (new Runner)->wrap('tag',Handler::send(...));}
 public function instance(){return (new Runner)->wrap('tag',new Handler);}
 public function invalid(){return (new Runner)->wrap('tag',[Handler::class,'hidden']);}
 public function magic(){return (new Runner)->wrap('tag',[Handler::class,'missing']);}
 public function dynamic($name){return (new Runner)->wrap('tag',[Handler::class,$name]);}
 public function stale(){ $f=fn()=>1; $g=&$f; $g=null; return $f(); }
 public function secret($password){return (new Runner)->wrap('tag',fn()=> $password);}
 public function shadow($q){$f=fn($q=5)=>$q; return $f();}
 public function escaped(){ $f=fn()=>1; store($f); return $f(); }
}
""")
    s = Settings(_env_file=None)
    with mounted(root, s) as runner:
        return scan_repository(
            runner,
            s,
            case_id=uuid4(),
            root=root,
            manifest={
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.iterdir()
                if p.suffix == ".php"
            },
            target="8.3",
            job_id=uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *a: None,
        )


def links(scan: PhpAstScannerResult) -> dict[str, CallbackLink]:
    return {x.site.caller: x for x in resolve_callbacks(scan, set(scan._snapshot), [])}


def test_binding_and_return(scan: PhpAstScannerResult) -> None:
    x = links(scan)["arrow"]
    assert x.status == "possible" and x.site.via == "container"
    assert required(x.site.value).this_bound and required(x.site.value).captures[0].line == 6
    assert x.site.position == 0 and required(x.invocation).position == 1
    assert required(x.invocation).formal == "job" and x.invocation_path == "Gate.php"
    assert (
        required(x.invocation).guards
        and required(x.invocation).return_line == required(x.invocation).line
    )
    assert required(links(scan)["explicit"].site.value).captures[0].origin == "parameter"
    assert not required(links(scan)["shadow"].site.value).captures


def test_escape_and_cardinality(scan: PhpAstScannerResult) -> None:
    facts = links(scan)
    assert not set(facts).intersection({"unused", "stale", "escaped", "secret", "dynamic"})
    assert "multiplicity" in facts["repeated"].reason
    for key in ("stored", "repeated", "changed", "reference", "invalid", "magic"):
        assert facts[key].status == "unresolved" and facts[key].invocation is None
    assert "password" not in str(facts)


@pytest.mark.parametrize(
    "name,kind,target",
    [
        ("pair", "array", "send"),
        ("first", "first_class", "send"),
        ("instance", "invokable", "__invoke"),
    ],
)
def test_legal_target(scan: PhpAstScannerResult, name: str, kind: str, target: str) -> None:
    x = links(scan)[name]
    assert x.status == "possible" and required(x.site.value).kind == kind
    assert x.target_symbol == "Desk\\Handler::" + target


def test_bounds_and_ambiguity(scan: PhpAstScannerResult) -> None:
    clone = scan.model_copy(deep=True)
    clone.files.reverse()
    assert links(clone) == links(scan)
    gate = next(f for f in clone.files if f.relative_path == "Gate.php")
    gate.declarations.append(gate.declarations[0])
    assert links(clone)["arrow"].status == "unresolved"
    clone = scan.model_copy(deep=True)
    clone._snapshot["Client.php"] = b"<?php"
    assert links(clone)["arrow"].status == "unresolved"
    clone.truncated = True
    assert links(clone) == {}


def test_offset_and_source_limits(scan: PhpAstScannerResult) -> None:
    clone = scan.model_copy(deep=True)
    client = next(f for f in clone.files if f.relative_path == "Client.php")
    arrow = next(s for s in client.callback_sites if s.caller == "arrow")
    required(arrow.value).offset += 1
    assert links(clone)["arrow"].status == "unresolved"
    client.callback_limit = True
    warnings: list[str] = []
    assert resolve_callbacks(clone, set(clone._snapshot), warnings) == []
    assert any("limit" in w for w in warnings)
    assert links(scan)["arrow"].status == "possible"


def test_legacy_payload_has_no_new_empty_fields(scan: PhpAstScannerResult) -> None:
    from app.schemas.capability_map import PhpParsedFileAst

    old = PhpParsedFileAst(relative_path="Plain.php", line_count=1).model_dump()
    assert "callback_limit" not in old and "callback_sites" not in old
    assert not PhpParsedFileAst.model_validate(old).callback_sites
