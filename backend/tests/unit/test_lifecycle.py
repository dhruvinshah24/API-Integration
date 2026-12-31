"""In-memory source fixtures only. Neither PHP nor provider endpoints are executed."""
from __future__ import annotations

import pytest
from tree_sitter import Node, Parser

from app.schemas.capability_map import CallerFlow, CapabilityMap, RuleOrigin
from app.services.ai.review_findings import ReviewPacket, inspect_packet
from app.services.analysis.lifecycle import PHP, body, extract, observe, src, walk
from app.services.planning.lifecycle import protects
from tests.fixtures_typed import sparse


def parse(code: str) -> Node:
    root = Parser(PHP).parse(("<?php class Sample {" + code + "}").encode()).root_node
    assert not root.has_error
    return root


def extract_rules(code: str, form: bool=False) -> list[RuleOrigin]:
    cls = parse(code)
    local = {src(m.child_by_field_name("name")): m for m in walk(cls, "method_declaration")}
    constants = {
        "self::" + src(n.named_children[0]): n.named_children[-1]
        for n in walk(cls, "const_element")
    }
    return extract(
        sparse(CapabilityMap, repo_source_id="repo"),
        "app/Input.php",
        "Sample::rules",
        local["rules"],
        local,
        constants,
        form,
    )


def flow_for(php: str) -> CallerFlow:
    f = CallerFlow(call_site_id="site", caller="A::f", routes=[], response="$r")
    m = next(walk(parse("function f(){" + php + "}"), "method_declaration"))
    observe(f, body(m))
    return f


def test_shared_rule_provenance_and_enum_parameters() -> None:
    rules = extract_rules(
        """
        const LIMITS = ['required','integer','min:1','max:12'];
        function rules(){return $this->shared();}
        function shared(){return [
        'box.id'=>self::LIMITS,
        'kind'=>['required','in:a,b'],
        'ship.*.zone'=>['required', Rule::in(['north','south'])],
        'colour'=>[Rule::enum(Colour::class)],
        'detail'=>['required_if:kind,a',new ValidDetail()],
        'other'=>$unknown];}
    """,
        True,
    )
    assert rules[0].rules == ["required", "integer", "min:1", "max:12"]
    assert rules[0].source.symbol_name == "Sample::shared"
    assert rules[0].source.line_start == 5
    assert rules[1].rules == ["required", "in:a,b"]
    assert rules[2].rules == ["required", "in:north,south"]
    assert rules[3].unresolved == ["enum:Colour"]
    assert rules[4].conditional and rules[4].unresolved
    assert rules[5].unresolved == ["dynamic"]


@pytest.mark.parametrize("factory", ["Validator::make", "$factory->make", "validator"])
@pytest.mark.parametrize(
    "consume,expected",
    [
        ("$v->errors();", False),
        ("$data=$v->validated();", True),
        ("if($v->fails()){return back();}", True),
        ("$v=$other;$v->validated();", False),
    ],
)
def test_enforcement(factory: str, consume: str, expected: bool) -> None:
    [r] = extract_rules(
        "function rules(){$v="
        + factory
        + "($input,['items.*.qty'=>'required|integer']);"
        + consume
        + "}"
    )
    assert r.enforced == expected


@pytest.mark.parametrize(
    "rule,ok",
    [
        ("required|in:north,south", True),
        ("required|in:north", False),
        ("nullable|required|in:north,south", False),
        ("sometimes|required|in:north,south", False),
        ("string", False),
        ("required|in:north,south,west", False),
    ],
)
def test_compare_validated_field(rule: str, ok: bool) -> None:
    [v] = extract_rules("function rules(){$in=$request->validate(['zone'=>'" + rule + "']);}")
    f = flow_for("")
    f.inputs = {"zone": v}
    assert (
        protects(
            f,
            {
                "type": "object",
                "required": ["zone"],
                "properties": {"zone": {"type": "string", "enum": ["north", "south"]}},
            },
        )
        == ok
    )


@pytest.mark.parametrize("number", [200, 201, 204])
def test_status_alone_never_validates_body(number: int) -> None:
    f = flow_for(f"if($r->status()!=={number}){{return $r;}}return $r;")
    assert f.rejection_gate and f.status == str(number) and not f.fields and not f.saved


def test_status_alias_and_nested_fields_are_observations_only() -> None:
    f = flow_for(
        "$s=$r->status();$body=$r->json();if($s!==200){return $r;}$v=$body['data']['value'];"
    )
    assert f.status == "200" and "data.value" in f.fields and not f.rejection_gate


@pytest.mark.parametrize(
    "failure,tag",
    [
        ("return false;", "generic"),
        ("throw new RuntimeException('error');", "generic"),
        ("throw new ProviderFailure($r);", "exception argument"),
        ("return $r;", "returned response"),
    ],
)
def test_diagnostic_loss(failure: str, tag: str) -> None:
    f = flow_for("if($r->failed()){" + failure + "}")
    assert f.diagnostic.startswith(tag) and not f.saved


def test_decoded_diagnostic_is_not_evidence_of_propagation() -> None:
    f = flow_for("$code=$r->json('code');if(!$r->successful()){return false;}")
    assert "code" in f.fields and not f.saved and f.diagnostic == "generic"


def test_distinct_response_not_credited() -> None:
    f = flow_for("if($other->status()!==200){return $r;}$v=$other->json('id');")
    assert not f.status and not f.fields


def test_mutated_response_is_uncertain() -> None:
    f = flow_for("$r=$other;if($r->status()!==204){return $r;}")
    assert f.limitations and not f.status


def test_successful_state_mutation_on_failure_is_not_safe() -> None:
    f = flow_for("if($r->status()!==201){$a->state='done';return $r;}return $r;")
    assert not f.rejection_gate and f.mutations == ["$a->state"]


def test_numeric_string_guard_is_weak() -> None:
    f = flow_for(
        "if($r->status()!==200||!is_numeric($r->json('depth'))){return $r;}"
        "$a->depth=$r->json('depth');return $r;"
    )
    assert f.fields["depth"] == ["numeric", "numeric_only", "assigned:$a->depth"]


def test_critic_does_not_clear_lifecycle_blocker() -> None:
    packet = ReviewPacket.model_construct(
        scope={},
        dispositions={},
        steps={},
        files={},
        questions=[],
        proposed_decision_keys={},
        unresolved_operations=[],
        blocked_steps={},
        unbound_blocking_question=False,
        compiled_symbols=[],
        pinned_symbols={},
        dependencies={},
        order={},
        specific_checks={},
        prerequisites=[],
        lifecycle_violations=["R"],
    )
    assert any(r.severity == "blocking" and r.requirement_id == "R" for r in inspect_packet(packet))
