"""Run a real parser scan against inert Laravel syntax, without executing PHP."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.services.ai.mock_provider import MockAIProvider
from evaluation.phase9 import run


def test_callable_references_and_private_factory_do_not_cross_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = r"""<?php
namespace App;
use Illuminate\Support\Facades\Http;
use Illuminate\Http\Client\PendingRequest;
class Catalog {
    private const API = 'https://catalog.example';
    private function transport(): PendingRequest {
        return Http::baseUrl(self::API)->withToken($this->token);
    }
    public function store(string $group, int $id, string $name): array {
        return $this->transport()->post("/groups/{$group}/entries/{$id}",
            ['name' => $name])->throw()->json();
    }
    public function unused(): array {
        return $this->transport()->post('/unused')->throw()->json();
    }
    public function callbacks() {
        return [Http::post(...), $this->store(...), strtoupper(...)];
    }
}
class Desk {
    public function save(Catalog $catalog, Entry $entry) {
        $group = $entry->group;
        return $catalog->store($group, $entry->id, $entry->name);
    }
    public function split(Entry $entry) {
        $group = $entry->group;
        return $this->parts($group);
    }
    private function parts(string $value) {
        [$left, $right] = explode('/', $value, 2);
        return [$left,$right];
    }
}
class Entry {}
"""
    root = tmp_path / "fixture"
    repo = root / "warehouse"
    repo.mkdir(parents=True)
    (repo / "Catalog.php").write_text(source)
    (repo / "composer.json").write_text(json.dumps({"require": {"laravel/framework": "^12.0"}}))
    contract = {
        "openapi": "3.0.3",
        "info": {"title": "Catalog", "version": "1"},
        "servers": [{"url": "https://catalog.example"}],
        "paths": {
            "/groups/{team}/{group}/entries/{entry}": {
                "post": {
                    "parameters": [
                        {"name": n, "in": "path", "required": True, "schema": {"type": "string"}}
                        for n in ("team", "group", "entry")
                    ],
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["id"],
                                        "properties": {"id": {"type": "integer"}},
                                    }
                                }
                            },
                        }
                    },
                }
            }
        },
    }
    (root / "depot.json").write_text(json.dumps(contract))
    pins = {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }
    (root / "pins.json").write_text(json.dumps(pins))
    monkeypatch.setattr(run, "ROOT", root)
    result = run.replay(tmp_path, MockAIProvider())
    clients = result["cap"].external_http_clients
    assert len(clients) == 1
    assert clients[0].bearer_token
    assert clients[0].factory_flow.segments == ["group", "group", "id"]
    assert clients[0].factory_flow.validated_fields == []
    assert clients[0].factory_flow.error_sources == []
    rows = result["matrix"].items
    assert [i.status for i in rows if i.category == "endpoint"] == ["already_implemented"]
    assert [i.status for i in rows if i.category == "response_handling"] == [
        "partially_implemented"
    ]
    assert len(result["draft"].api_integration_steps) == 1
