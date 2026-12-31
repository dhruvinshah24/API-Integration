"""Inspect approved test declarations without loading or executing repository PHP."""

from __future__ import annotations

import base64
import json
import uuid

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.ai import SupportingTestScope
from app.services.analysis.ast_runner import (
    AstOutputLimitExceededError,
    AstRunnerTransientError,
    run_bounded_subprocess,
)
from app.services.php_validation_sandbox import PhpValidationSandbox

_INSPECT = r"""
require '/app/vendor/autoload.php';
use PhpParser\Node;
use PhpParser\Node\Stmt;

function inspectSource(string $source, array $scope, bool $new, bool $complete): array {
    $parser = (new PhpParser\ParserFactory())->createForNewestSupportedVersion();
    $nodes = $parser->parse($source);
    $resolver = new PhpParser\NodeTraverser(new PhpParser\NodeVisitor\NameResolver());
    $nodes = $resolver->traverse($nodes);
    $classes = [];
    foreach ($nodes as $statement) {
        $body = $statement instanceof Stmt\Namespace_ ? $statement->stmts : [$statement];
        foreach ($body as $node) {
            if ($node instanceof Stmt\Class_) {
                $classes[] = $node;
            } elseif ($new && !($node instanceof Stmt\Use_ || $node instanceof Stmt\GroupUse
                || ($node instanceof Stmt\Declare_ && $node->stmts === null
                    && count($node->declares) === 1
                    && $node->declares[0]->key->toString() === 'strict_types'
                    && $node->declares[0]->value instanceof Node\Scalar\Int_
                    && $node->declares[0]->value->value === 1))) {
                throw new DomainException();
            }
        }
    }
    if (count($classes) !== 1
        || ($classes[0]->namespacedName ?? null)?->toString() !== $scope['class']) {
        throw new DomainException();
    }
    $class = $classes[0];
    $bases = ['Tests\TestCase', 'PHPUnit\Framework\TestCase'];
    if ($class->isAbstract() || ($new && ($class->attrGroups || $class->implements
        || !in_array($class->extends?->toString(), $bases, true)))) {
        throw new DomainException();
    }
    $found = [];
    $ranges = [];
    foreach ($class->stmts as $member) {
        if (!$member instanceof Stmt\ClassMethod
            || !in_array($member->name->toString(), $scope['methods'], true)) {
            if ($new) {
                throw new DomainException();
            }
            continue;
        }
        $name = $member->name->toString();
        if (isset($found[$name]) || !$member->isPublic() || $member->isStatic()
            || $member->params || $member->attrGroups || !$member->stmts) {
            throw new DomainException();
        }
        $found[$name] = true;
        $ranges[] = [$member->getStartFilePos(), $member->getEndFilePos()];
    }
    if ($complete && count($found) !== count($scope['methods'])) {
        throw new DomainException();
    }
    foreach (array_reverse($ranges) as [$start, $end]) {
        if ($start < 0 || $end < $start) {
            throw new DomainException();
        }
        $source = substr_replace($source, '', $start, $end - $start + 1);
    }
    return array_values(array_filter(token_get_all($source), static fn ($token) =>
        !is_array($token) || $token[0] !== T_WHITESPACE));
}

try {
    $scope = json_decode(stream_get_contents(STDIN, 3000000), true, flags: JSON_THROW_ON_ERROR);
    $new = $scope['before'] === null;
    $after = inspectSource(base64_decode($scope['after'], true), $scope, $new, true);
    if (!$new) {
        $before = inspectSource(base64_decode($scope['before'], true), $scope, false, false);
        $withoutLineNumbers = static fn ($tokens) => array_map(
            static fn ($t) => is_array($t) ? [$t[0], $t[1]] : $t, $tokens);
        if ($withoutLineNumbers($before) !== $withoutLineNumbers($after)) {
            throw new DomainException();
        }
    }
} catch (Throwable) {
    exit(65);
}
"""


def verify_supporting_test_source(
    settings: Settings, scope: SupportingTestScope, before: bytes | None, after: bytes
) -> None:
    if max(len(before or b""), len(after)) > 1_048_576:
        raise ValidationDomainError("Supporting test source exceeds the inspection limit.")
    payload = json.dumps({
        "class": scope.test_class,
        "methods": scope.test_methods,
        "before": base64.b64encode(before).decode("ascii") if before is not None else None,
        "after": base64.b64encode(after).decode("ascii"),
    }).encode()
    name = f"iap-test-scope-{uuid.uuid4().hex}"
    try:
        docker = PhpValidationSandbox.docker()
        result = run_bounded_subprocess(
            [
                *docker, "run", "--rm", "--pull=never", "--name", name, "-i", "--network=none",
                "--read-only", "--ipc=none", "--user=65532:65532", "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true", "--memory=256m", "--memory-swap=256m",
                "--cpus=0.5", "--pids-limit=32", "--log-driver=none",
                "--entrypoint=php", settings.php_ast_image, "-r", _INSPECT,
            ],
            input_bytes=payload,
            timeout_seconds=settings.repo_parse_timeout_seconds,
            max_stdout_bytes=4096,
            max_stderr_bytes=4096,
            on_terminate=lambda: PhpValidationSandbox._remove(docker, name),
        )
    except AstRunnerTransientError as exc:
        raise ValidationDomainError("Supporting test source inspection timed out.") from exc
    except (OSError, AstOutputLimitExceededError) as exc:
        raise ValidationDomainError("Supporting test source inspection is unavailable.") from exc
    if result.returncode == 65:
        raise ValidationDomainError(
            "Supporting PHP class or methods differ from approved test scope."
        )
    if result.returncode != 0:
        raise ValidationDomainError("Supporting test source inspection is unavailable.")
