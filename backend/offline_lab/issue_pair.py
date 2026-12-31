"""Pinned two-job regression fixture. Never connected to the delivery workflow."""

from pathlib import Path

from app.services.repair.candidate import Bundle
from app.services.repair.coordinated import Replacement
from app.services.repair.generate import require
from offline_lab.framework_probe import SOURCES

LEDGER = Path(__file__).with_name("issue_ledger.php")
FIRST = "app/Jobs/CreateIssue.php"
SECOND = "app/Jobs/UpdateIssue.php"


def pair(b: Bundle, steps: tuple[str, ...]) -> tuple[Replacement, ...]:
    require(
        len(steps) == 3
        and all(b.manifest.get(k) == SOURCES["tracker/" + k] for k in (FIRST, SECOND)),
        "Unsupported fixture",
    )
    edits = []
    for path, create in ((FIRST, True), (SECOND, False)):
        claim = "true" if create else "false"
        fields = "'title', 'body'" if create else "'title', 'body', 'state'"
        verb = (
            "post(env('GITHUB_REPO').'/issues', $this->issue)"
            if create
            else "patch($repo . '/issues/' . $number, $payload)"
        )
        first = "$original = $this->issue;\n        $this->issue = $payload;" if create else ""
        last = "$this->issue = $original;" if create else ""
        code = r"""{
        $repo = env('GITHUB_REPO');
        $local = $this->issue['id'] ?? null;
        if (!is_int($local) || !is_string($repo) || $this->attempts() !== 1) {
            throw new \LogicException('Unverified write or retry.');
        }
        $payload = [];
        foreach ([FIELDS] as $key) {
            $present = is_array($this->issue)
                ? array_key_exists($key, $this->issue)
                : isset($this->issue[$key]);
            if ($present) $payload[$key] = $this->issue[$key];
        }
        if (EMPTY_CHECK) throw new \LogicException('Missing issue data.');
        $ledger = app(\OfflineReview\IssueLedger::class);
        $number = $ledger->claim($repo, $local, CREATE);
        FIRST
        $response = null;
        try {
            $response = Http::withHeaders([
            'Accept' => 'application/vnd.github+json',
            'Authorization' => env('GITHUB_TOKEN')
        ])->VERB;
        } catch (\Throwable) {
            // Keep provider details private and reconcile without automatic resubmission.
        } finally {
            LAST
        }
        $ledger->finish($local, $number, $response);
    }"""
        code = code.replace("CREATE", claim).replace("FIELDS", fields).replace("VERB", verb)
        code = code.replace(
            "EMPTY_CHECK", "!isset($payload['title'])" if create else "$payload === []"
        )
        code = code.replace("FIRST", first).replace("LAST", last)
        if not create:
            code = code.replace("        \n", "").replace("} finally {\n            }", "}")
        edits.append(
            Replacement(
                path,
                "App\\Jobs\\" + Path(path).stem + "::handle",
                steps[:1] if create else steps[1:],
                code.encode(),
            )
        )
    return tuple(edits)
