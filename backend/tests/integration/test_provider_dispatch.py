"""Test the selector, registration and caller together on inert PHP."""
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from app.core.config import Settings
from app.services.analysis.batches import scan_repository
from app.services.analysis.provider_dispatch import DispatchIndex
from evaluation.enterprise import measure as api


def test_conditional_dispatch(tmp_path: Path) -> None:
    code = r"""<?php
namespace Branch;
use Illuminate\Support\ServiceProvider;
interface Transport { public function send(); }
abstract class Base implements Transport {}
class Client extends Base {
    public static function id(){return 'client';}
    public function send() {}
}
class Registration extends ServiceProvider {
    public function boot() { $this->client(); }
    private function client() {
        Registry::make(Client::id())->handler(Client::class)->register();
    }
}
class Account {
    public function transport(): Transport {
        $type = config('services.'.$this->driver.'.handler');
        $service = new $type($this);
        return $service;
    }
}
class Submit {
    protected Account $account;
    public function run(){ $this->account->transport()->send(); }
}
"""
    samples = {
        "Good": code,
        "WrongHandler": code.replace("handler(Client", "handler(Other"),
        "WrongId": code.replace("make(Client", "make(Other"),
        "NoBoot": code.replace("$this->client();", ""),
        "NoRegister": code.replace("->register()", ""),
        "WrongVariable": code.replace("new $type", "new $other"),
        "WrongContract": code.replace("implements Transport", "implements Other"),
        "WrongCaller": code.replace("transport()->send", "other()->send"),
        "NoReceiver": code.replace("protected Account", "protected Another"),
        "Ambiguous": code.replace(
            "class Submit",
            "class Duplicate {protected Account $account; "
            "function call(){ $this->account->transport()->send(); }} class Submit",
        ),
    }
    root = tmp_path / "src"
    root.mkdir()
    manifest = {}
    for key, src in samples.items():
        file = root / f"{key}.php"
        data = src.replace("namespace Branch;", f"namespace {key};").encode()
        file.write_bytes(data)
        manifest[file.name] = sha256(data).hexdigest()
    conf = Settings(_env_file=None, storage_root=tmp_path)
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
    assert len(ast.files) == len(samples) and not any(f.parse_errors for f in ast.files)
    index = DispatchIndex(ast)
    branch = index.branch(r"Good\Client::send")
    assert branch and branch.contract == r"Good\Transport"
    assert not branch.registry_declared
    assert "Submit::run" in branch.caller and "Account::transport" in branch.selector
    for key in samples.keys() - {"Good"}:
        assert index.branch(key + r"\Client::send") is None, key
    assert (
        DispatchIndex(ast.model_copy(update={"truncated": True})).branch(r"Good\Client::send")
        is None
    )
