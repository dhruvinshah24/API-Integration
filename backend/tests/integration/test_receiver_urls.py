"""Static input only. No fixture code is executed."""
from hashlib import sha256
from itertools import chain
from pathlib import Path
from uuid import uuid4

from app.core.config import Settings
from app.schemas.capability_map import AstMethodCall, AstStaticCall
from app.services.analysis.batches import scan_repository
from app.services.analysis.receiver_urls import ReceiverIndex
from evaluation.enterprise import measure as api
from tests.fixtures_typed import required


def test_receiver_associations(tmp_path: Path) -> None:
    samples = {
        "Base.php": """<?php
namespace Example;
abstract class Base { protected string $url='https://sample.test/v1'; }
trait Host { protected $url='https://trait.test'; }
""",
        "Client.php": """<?php
namespace Example;
use Illuminate\\Support\\Facades\\Http;
class Client extends Base {
    function send() {
        $r=Http::withToken($this->token)->post($this->url.'/tasks', [
            'name'=>$this->model->name,'extra'=>['zone'=>config('app.zone')]
        ]);
        if($r->status()!=201) { $this->problem($r); }
        return $r->json()['id'];
    }
    private function problem($r) { throw new RuntimeException($r->json('error')['message']); }
    function check() {
        $r=Http::get($this->url.'/tasks/'.$this->model->data['id']);
        if(!$r->ok()) return false;
        return $r->json();
    }
    function local() { $base=$this->url; return Http::get($base.'/other'); }
    function interpolated() { return Http::get("{$this->url}/sample"); }
    private function path($piece) { return $this->url.'/'.$piece; }
    function helper() { return Http::get($this->path('test')); }
    function duplicate() { return Http::get($this->url.'//test'); }
    function unrelated() { return Http::get($other->url.'/test'); }
}
class Other extends Base { protected $url='https://other.test';
    function send() { return Http::get($this->url.'/tasks'); } }
class T { use Host; function send() { return Http::get($this->url.'/tasks'); } }
class Constructor { protected string $url;
    function __construct() { $this->url='https://fixed.test'; }
    function send() { return Http::get($this->url.'/tasks'); } }
class Unknown { protected $url='https://old.test';
    function __construct($url) { $this->url=$url; }
    function send() { return Http::get($this->url.'/tasks'); } }
class Mutable { protected $url='https://old.test';
    function set($x) { if ($x) $this->url='https://new.test'; }
    function send() { return Http::get($this->url.'/tasks'); } }
class StaticHost { protected static $url='https://static.test';
    function send() { return Http::get(self::$url.'/tasks'); } }
""",
        "tests/Feature/ExampleTest.php": """<?php
use Illuminate\\Support\\Facades\\Http;
test('store', function () {
    Http::fake(['sample.test/v1/tasks'=>Http::response([],201)]);
    Http::assertSent(fn($req)=>$req['name']==='chosen');
});
""",
    }
    conf = Settings(_env_file=None, storage_root=tmp_path)
    root = tmp_path / "src"
    manifest = {}
    for name, text in samples.items():
        file = root / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_bytes(text.encode())
        manifest[name] = sha256(text.encode()).hexdigest()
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
    idx = ReceiverIndex(ast)
    seen = {
        required(c.symbol_name).split("\\")[-1]: required(
            idx.resolve(required(c.symbol_name), c.outbound.flow)
        )
        for f in ast.files
        for c in chain[AstMethodCall | AstStaticCall](f.static_calls, f.method_calls)
        if c.outbound
    }
    assert seen["Client::send"].target == "https://sample.test/v1/tasks"
    assert required(seen["Client::send"].guard_info).fields == ["error.message"]
    assert required(seen["Client::send"].receiver_url).test_fakes
    assert required(seen["Client::check"].guard_info).failure == "return_false"
    assert required(seen["Client::check"].receiver_url).segments == ["$this->model->data['id']"]
    assert required(seen["Client::check"].target).endswith("/tasks/{dyn}")
    assert required(seen["Client::local"].target).endswith("/other")
    assert required(seen["Client::interpolated"].target).endswith("/sample")
    assert required(seen["Client::helper"].target).endswith("/test")
    for key, host in [("Other", "other"), ("Constructor", "fixed"), ("T", "trait")]:
        assert seen[key + "::send"].target == f"https://{host}.test/tasks"
    for method in (
        "Unknown::send",
        "Mutable::send",
        "StaticHost::send",
        "Client::duplicate",
        "Client::unrelated",
    ):
        assert not seen[method].target
