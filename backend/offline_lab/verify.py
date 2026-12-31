"""Oracle for the reviewed fixture. Never import this module in analysis or planning."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.schemas.documentation import ServiceSpec
from app.services.repair.generate import require


def behaviour(rows: dict[str, Any]) -> dict[str, bool]:
    results = {}
    for key, row in rows.items():
        failed = key not in {"empty", "single", "two_rows", "repeat", "roundtrip", "write_error"}
        ids = {
            "single": [42],
            "two_rows": [42, 53],
            "repeat": [42, 42],
            "write_error": [42],
            "bad_page_two": [42],
        }.get(key, [])
        successes = (
            []
            if key == "write_error"
            else [[i, "alpha" if i == 42 else "beta"] for i in dict.fromkeys(ids)]
        )
        if key == "write_error":
            expected = "RuntimeException:local failure"
        elif failed:
            expected = (
                "RuntimeException:Provider request failed."
                if key in {"304", "422", "503", "bad_page_two", "transport"}
                else "UnexpectedValueException:Invalid provider response."
            )
        else:
            expected = "rendered"
        pages = {"repeat": 3, "single": 2, "two_rows": 2, "bad_page_two": 2}.get(key, 1)
        ok = (
            row["outcome"] == expected
            and row["writes"] == ids
            and row["records"] == successes
            and len(row["urls"]) == pages == row["closed"]
            and row["warnings"] == 0
        )
        if key == "roundtrip":
            ok = ok and parse_qsl(urlsplit(row["urls"][0]).query) == [
                ("q", "C++ & tea ☕#x"),
                ("sort", "stars"),
                ("order", "desc"),
                ("page", "1"),
            ]
        results[key] = ok
    return results


def contract(spec: ServiceSpec, rows: dict[str, Any], base: dict[str, Any]) -> dict[str, bool]:
    (ep,) = spec.endpoints
    (server,) = spec.base_urls
    params = {p.name: p for p in ep.parameters}
    require(
        ep.method == "GET"
        and not ep.request_body
        and not ep.auth_scheme_names
        and {p.name for p in params.values() if p.required} == {"q"},
        "Operation changed",
    )
    schema = next(x for x in ep.responses if x.status_code == "200").schemas_by_content_type[
        "application/json"
    ]
    require(
        set(schema["required"]) == {"total_count", "items", "incomplete_results"},
        "Review the new schema independently",
    )
    checks = {}
    for key, row in rows.items():
        # cURL GET by default. Only user agent and RETURNTRANSFER options allowed.
        checks[key + "/options"] = bool(row["options"]) and all(
            set(o) == {"19913", "10018"} and o == base["empty"]["options"][0]
            for o in row["options"]
        )
        for n, url in enumerate(row["urls"], 1):
            parts = urlsplit(url)
            pairs = parse_qsl(parts.query, keep_blank_values=True)
            actual = dict(pairs)
            checks[f"{key}/{n}"] = (
                f"{parts.scheme}://{parts.netloc}{parts.path}" == server.url.rstrip("/") + ep.path
                and not parts.fragment
                and len(actual) == len(pairs)
                and actual
                == {"q": "C++ & tea ☕#x", "sort": "stars", "order": "desc", "page": str(n)}
                and actual["sort"] in params["sort"].schema_def["enum"]
                and actual["order"] in params["order"].schema_def["enum"]
                and "%2B" in parts.query
                and "%20" in parts.query
            )
    checks["status and consumed fields"] = all(behaviour(rows).values())
    return checks


def inspect_probes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, bool]:
    require(before.keys() == after.keys(), "Changed test inventory")
    # A broken harness or a generic exception cannot count as reproducing the defects.
    return {
        "roundtrip": "&amp;" in before["roundtrip"]["urls"][0]
        and not behaviour(before)["roundtrip"],
        "503": bool(before["503"]["writes"]) and before["503"]["outcome"] == "rendered",
        "single": before["single"]["writes"] == [42, None],
        "write_error": before["write_error"]["outcome"] == "rendered"
        and before["write_error"]["writes"] == [42],
    }
