"""Typed local validation and upstream status provenance, using the isolated parser."""

from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.services.planning.gap_matcher import _simple_string_body
from evaluation.enterprise.measure import mounted


def test_typed_guard_and_response_ownership(tmp_path: Path) -> None:
    php = r"""<?php
use Illuminate\Support\Facades\Http;
final class Courier {
    public function send(string $id) {
        if (trim($id) === '') { throw new \InvalidArgumentException(); }
        return Http::withHeaders(['X'=>'ok'])->post('https://ship.test/send', ['code'=>$id]);
    }
    public function mixed($id) {
        if (trim($id) === '') { return false; }
        return Http::withHeaders(['X'=>'ok'])->post('https://ship.test/mixed', ['code'=>$id]);
    }
    public function rewritten(string $id) {
        if (trim($id) === '') { return false; }
        $id = '';
        return Http::withHeaders(['X'=>'ok'])->post('https://ship.test/reset', ['code'=>$id]);
    }
}
final class Desk {
    public function __construct(private Courier $api) {}
    private function audit($value): void { $log = $value->status(); }
    private function replace(&$value): void { $value = null; }
    public function submit($id) {
        $reply = $this->api->send($id);
        $this->audit($reply);
        if ($reply->status() !== 201 || !is_string($reply->json('code'))
            || trim($reply->json('code')) === '' || $reply->json('mode') !== $id->mode) {
            return false;
        }
        return true;
    }
    public function close($id) {
        $reply = $this->api->send($id);
        $this->audit($reply);
        if ($reply->status() !== 204) { return false; }
        return true;
    }
    public function replaced($id) {
        $reply = $this->api->send($id);
        $this->replace($reply);
        if ($reply->status() !== 204) { return false; }
    }
    public function wrong($id) {
        $reply = $this->api->send($id);
        $this->audit($reply);
        if ($other->status() !== 204) { return false; }
    }
    public function inverted($id) {
        $reply = $this->api->send($id);
        if ($reply->status() === 204) { return false; }
    }
}
"""
    (tmp_path / "Desk.php").write_text(php)
    with mounted(tmp_path, Settings(_env_file=None)) as parser:
        scan = parser.run_scan(
            snapshot_dir=tmp_path,
            allowed_relative_paths={"Desk.php"},
            target_php_version="8.3",
            job_id=uuid4(),
            attempt=1,
        )
    calls = scan.files[0].method_calls
    posts = [c for c in calls if c.method_name == "post"]
    assert len(posts) == 3
    assert [
        [(g.path, g.rule) for g in c.outbound.flow.payload_guards]
        for c in posts
        if c.outbound and c.outbound.flow
    ] == [[("code", "nonblank_string")], [], []]
    guards = {
        c.symbol_name: c.upstream_status_check
        for c in calls
        if c.upstream_status_check and c.upstream_status_check.rejects_other_status
    }
    assert set(guards) == {"Desk::submit", "Desk::close"}
    assert guards["Desk::submit"].target_symbol == "Courier::send"
    assert set(guards["Desk::submit"].checked_json_fields) == {"mode", "code"}
    assert guards["Desk::close"].status_code == 204


@pytest.mark.parametrize(
    "extra", [{"enum": ["one"]}, {"minLength": 2}, {"pattern": "abc"}, {"maxLength": 5}]
)
def test_nonblank_guard_does_not_prove_stricter_rules(extra: dict[str, object]) -> None:
    field = {"type": "string", "minLength": 1}
    body = {"type": "object", "required": ["id"], "properties": {"id": field}}
    assert _simple_string_body(body, {"id"})
    assert not _simple_string_body(body, {"different"})
    assert not _simple_string_body({**body, "properties": {"id": {**field, **extra}}}, {"id"})
