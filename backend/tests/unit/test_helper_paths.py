from typing import Any

import pytest

from app.services.analysis.helper_paths import trace
from app.services.repair.candidate import digest

HELPER = rb"""<?php
use Illuminate\Support\Facades\Http;
function relay($path,$action='get',$body=[],$timeout=10){
    $transport=Http::platform();
    $answer=$transport->$action($path,$body);
    return ['data'=>collect($answer->json())];
}
"""
JOB = rb"""<?php
namespace App\Jobs;
class Reserve {
    private function submit($pair){
        $answer=relay("orgs/{$pair}/holds",'post',['limit'=>3]);
        return (int) $answer['data']->get('sequence');
    }
    function handle($pair){
        $id=$this->submit($pair);
        Slot::whereKey(5)->update(['remote_sequence'=>$id]);
    }
    function show($pair){
        return relay("orgs/{$pair}/holds",timeout:45);
    }
}
"""
PATH = "/orgs/{org}/{branch}/holds"


def inspect(
    helper: bytes = HELPER, job: bytes = JOB, more: dict[str, bytes] | None = None
) -> list[dict[str, Any]]:
    sources = {"support/helpers.php": helper, "app/Jobs/Reserve.php": job, **(more or {})}
    return trace(
        sources, {k: digest(x) for k, x in sources.items()}, ["POST " + PATH, "GET " + PATH]
    )


def test_return_path_and_named_arguments() -> None:
    post, get = inspect()
    assert post["kind"] == "return_to_write" and post["operation"] == "POST " + PATH
    assert "integer cast of sequence" in post["chain"][-3]
    assert "remote_sequence" in post["chain"][-1]
    assert get["kind"] == "helper_dispatch" and get["operation"] == "GET " + PATH


@pytest.mark.parametrize("change", [b"$id=5;", b"if ($id) return;", b"$other = $id;"])
def test_no_unverified_intermediate_write(change: bytes) -> None:
    assert inspect(job=JOB.replace(b"Slot::", change + b"Slot::"))[0]["kind"] == "helper_dispatch"


def test_no_shadowed_helper_or_fake_evidence() -> None:
    assert not inspect(more={"src/two.php": HELPER})
    assert not inspect(helper=HELPER.replace(b"platform", b"fake"))
    assert not inspect(helper=HELPER.replace(b"$transport=", b"$action='put';$transport="))
    assert not inspect(helper=b"<?php", more={"tests/Fake.php": HELPER})
    assert not inspect(helper=HELPER.replace(b"Http;", b"Other;"))
    assert not inspect(
        job=JOB.replace(b"namespace App\\Jobs;", b"namespace App\\Jobs; use function Foo\\relay;")
    )


def test_route_must_match_literal_segments_and_verb() -> None:
    assert not inspect(job=JOB.replace(b"/holds", b"/holds/files"))
    assert len(inspect(job=JOB.replace(b"'post'", b"$dynamic"))) == 1
    assert len(inspect(job=JOB.replace(b"timeout:45", b"action:'delete'"))) == 1


def test_closure_requires_invocation_and_no_ambiguity() -> None:
    code = rb"""<?php
use Illuminate\Support\Facades\Http;
function grant($host,$tenant){
    return (function() use ($host,$tenant) {
        return Http::withToken('placeholder')->post("{$host}/orgs/{$tenant}/grants");
    })();
}"""
    ops = ["POST /orgs/{tenant}/grants"]

    def evidence(raw: bytes, ops: list[str]) -> list[dict[str, Any]]:
        return trace({"auth.php": raw}, {"auth.php": digest(raw)}, ops)

    assert evidence(code, ops)[0]["kind"] == "immediate_closure"
    assert not evidence(code.replace(b"})()", b"})"), ops)
    assert not evidence(code, ops + ["POST /orgs/{client}/grants"])
    with pytest.raises(ValueError, match="mismatch"):
        trace({"auth.php": code}, {"auth.php": "stale"}, ops)


def test_webhook_primary_key_vs_binding() -> None:
    from app.services.analysis.helper_paths import webhook_sites

    source = rb"""<?php
namespace App\Events;
use Vendor\SyncWebhook;
use App\Models\Ticket;
class Merge {
    function handle(SyncWebhook $event) {
        Ticket::updateOrCreate(['id'=>$event->payload('ticket.number')],[]);
        Ticket::find($event->payload('ticket.number'));
        Ticket::updateOrCreate(['remote'=>$event->payload('ticket.number')],[]);
        // Ticket::find($event->payload('commented'));
    }
}"""
    hits = webhook_sites({"app/Events/Merge.php": source, "tests/Other.php": source})
    assert [x["access"] for x in hits] == ["updateOrCreate", "find"]
    assert all(x["model"] == r"App\Models\Ticket" for x in hits)
    assert not webhook_sites({"app/Events/Merge.php": source.replace(b"SyncWebhook", b"Other")})
