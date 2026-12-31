# Native planning providers on Windows

The API queues work. The worker runs the planner and the separate critique with the same provider and model. Changing providers affects future jobs handled by this worker across workspaces. It does not change saved plans, replace deterministic matching or approve work.

## Configuration

From the checkout root in PowerShell, use the ignored root `.env` for non-secret settings. Preserve existing entries and edit each setting in place. Do not replace the file with the template.

```powershell
git check-ignore .env backend/.env
notepad.exe (Join-Path (Get-Location) '.env')
```

When started in backend, process variables override backend/.env, which overrides the repository .env. The port 5200 launcher previously set AI_PROVIDER and AI_MODEL explicitly. Update those overrides or remove them from both service launch environments. Do not put keys in a synced directory, frontend, VITE_ variable, command argument, chat, screenshot or tracked file. Use a secret manager or the masked PowerShell prompt below.

Choose one profile. Native model IDs are examples. Check model availability, schema support and pricing in your provider account first.

| AI_PROVIDER | AI_MODEL | Server credential | Fixed native host |
|---|---|---|---|
| mock | mock-planner-v1 | None | Offline |
| gemini | gemini-3.1-flash-lite | GEMINI_API_KEY | generativelanguage.googleapis.com |
| anthropic | claude-sonnet-4-6 | ANTHROPIC_API_KEY | api.anthropic.com |

Leave AI_ENDPOINT_URL empty. AI_ALLOWED_ENDPOINT_HOSTS can be empty for native adapters because each has a fixed HTTPS endpoint. An explicit allowlist must include the selected host. AI_API_KEY and AI_ENDPOINT_URL remain for httpx_openai_compatible only. There is no automatic provider or credential fallback.

## Restart on the existing development profile

Check Jobs and wait for active work to finish. Use a private development queue with no unrelated pending jobs. Retention cleanup runs with the normal worker. Check deadlines before restarting. Use two PowerShell windows initialized with the existing backend profile, including the database, JWT, storage, parser and retention settings. The frontend stays on port 5200 and proxies to 8200. A new bare terminal can default to a different database. Do not proceed if the original profile is unavailable or the target check fails.

From the checkout root in each window, run the following. Set the first two variables to one row above. A masked prompt is only needed for a native provider when the key is not already injected securely.

```powershell
Set-Location .\backend
$env:AI_PROVIDER = 'mock'
$env:AI_MODEL = 'mock-planner-v1'
$env:AI_REVIEW_MAX_CALLS = '2'
$env:AI_MAX_VALIDATION_ATTEMPTS = '1'
$env:AI_MAX_OUTPUT_TOKENS = '4096'
if ($env:AI_PROVIDER -in 'anthropic','gemini') {
    $name = $env:AI_PROVIDER.ToUpperInvariant() + '_API_KEY'
    if (-not [Environment]::GetEnvironmentVariable($name, 'Process')) {
        $masked = Read-Host $name -AsSecureString
        [Environment]::SetEnvironmentVariable($name, [System.Net.NetworkCredential]::new('', $masked).Password, 'Process')
        Remove-Variable masked
    }
}
$python = '.\.venv\Scripts\python.exe'
@'
from app.core.config import get_settings
from app.services.ai.runner import build_ai_provider
from sqlalchemy.engine import make_url
s = get_settings()
url = make_url(s.database_url)
if url.database != 'nexamart_iap' or url.port != 55436 or url.host not in ('localhost','127.0.0.1'):
    raise SystemExit('Wrong database target for this port 5200 profile. Stop.')
print(url.database, url.port, s.storage_root, s.php_ast_image, s.repo_parser_version)
print(build_ai_provider(s).provider_name, s.ai_model, s.ai_review_max_calls)
'@ | & $python -
if ($LASTEXITCODE -ne 0) { throw 'Stop before restart' }
```

Compare both outputs and verify the existing storage path. The provider construction check sends no request. Stop only the old development worker and backend with Ctrl+C in their owning terminals or the original service manager's graceful stop. Wait for shutdown. Never start a parallel worker against the same queue or kill all Python processes. No database migration or frontend restart is needed.

Window one runs the backend.

```powershell
& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8200
```

Window two checks the proxy and starts the worker.

```powershell
Invoke-RestMethod http://127.0.0.1:5200/api/v1/health
& $python -m app.worker
```

Check database health and worker registration. A green health endpoint cannot verify provider access. For routine offline development restore mock and mock-planner-v1, remove temporary key and limit overrides from both launcher environments and restart both. Close the temporary shells when finished.

## First billable request

1. Confirm permission to send the sanitized case context to the vendor. Use a disposable synthetic case with no customer data. Never submit a key through the application.
2. Check current prices and remaining credit. Set an enforceable provider-side limit or use an isolated low-credit account. Decide the maximum acceptable spend **before** generating a plan. Stop if spend is uncertain. One plan normally needs two calls. The settings above permit just the draft and critique. A malformed answer may stop the run. Do not repeatedly click Generate.
3. Optionally set AI_INPUT_COST_PER_1M_TOKENS_USD and AI_OUTPUT_COST_PER_1M_TOKENS_USD to verified rates for this model. Estimates use reported prompt and completion counts. Missing counts or rates leave cost unavailable. Gemini thinking, cached input, pricing tiers and other fees may differ. AI_REVIEW_TOKEN_BUDGET is a conservative reservation limit, not a billing cap.
4. On Integrations, upload the synthetic repository and OpenAPI file, run both analyses and Gap Analysis. Only after spending approval, generate one plan. Check Jobs, AI review history, attempt ordinal, model, prompt version, usage, latency, truncation and provider billing. Stop before approval or execution. Compare with the offline case and restore mock.

## Protocol and limits

Gemini uses [generateContent](https://ai.google.dev/api/generate-content) with x-goog-api-key and generationConfig.responseJsonSchema. Claude uses [Messages](https://platform.claude.com/docs/en/api/messages/create) with x-api-key, anthropic-version 2023-06-01 and output_config.format. Both use the shared pinned transport and fail on redirects, invalid responses and oversized bodies.

The adapters inline reachable planner and critic definitions and project a JSON Schema subset. Claude requests list fields explicitly to reduce optional grammar branches. Use empty lists for inapplicable sections. Some constraints, including string lengths and constant values, are enforced locally. The original Pydantic, provenance, scope and review checks remain mandatory. A provider may reject a large schema, time out during compilation, refuse a request or truncate output. No plain-text fallback is used. See [Claude schema limits](https://platform.claude.com/docs/en/build-with-claude/structured-outputs/schema-rules) and [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output). Offline HTTP fixtures do not verify live schema acceptance.
