<?php

declare(strict_types=1);

require '/app/vendor/autoload.php';
require __DIR__ . '/outbound_flow.php';
require __DIR__ . '/transactions.php';
require __DIR__ . '/callable_facts.php';
require __DIR__ . '/laravel_transport.php';

use PhpParser\Comment\Doc;
use PhpParser\Error;
use PhpParser\ErrorHandler;
use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Name;
use PhpParser\Node\Scalar;
use PhpParser\Node\Stmt;
use PhpParser\NodeTraverser;
use PhpParser\NodeVisitorAbstract;
use PhpParser\ParserFactory;
use PhpParser\PhpVersion;

const AST_SCHEMA_VERSION = '1.0';
const NIKIC_PINNED_VERSION = '5.10.0';
const DEFAULT_MAX_FILES = 3000;
const DEFAULT_MAX_FILE_BYTES = 2097152;
const DEFAULT_MAX_RECORDS_PER_FILE = 2000;
const DEFAULT_MAX_RECORDS_TOTAL = 50000;
const DEFAULT_MAX_OUTPUT_BYTES = 10485760;

/**
 * Scrub common secret literals from AST excerpts and string arguments before emission.
 */
function redactSnippet(string $text): string
{
    $cleaned = $text;
    $cleaned = (string) preg_replace('/:(\/\/[^:\s\/@]+:)([^@\s\/]+)(@)/', ':$1[REDACTED]$3', $cleaned);
    $cleaned = (string) preg_replace('/([a-z0-9+.\-]+:\/\/[^:\s\/@]+:)([^@\s\/]+)(@)/i', '$1[REDACTED]$3', $cleaned);
    $cleaned = (string) preg_replace('/\b(?:sk_live|sk_test|rk_live|rk_test|ghp|gho|ghu|xox[baprs]|AIza)[A-Za-z0-9_\-]{8,}/', '[REDACTED_TOKEN]', $cleaned);
    $cleaned = (string) preg_replace('/\bAKIA[0-9A-Z]{16}\b/', '[REDACTED_AWS_KEY]', $cleaned);
    $cleaned = (string) preg_replace('/\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b/', '[REDACTED_JWT]', $cleaned);
    $cleaned = (string) preg_replace(
        '/\b((?:password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|credential|x-api-key|x-auth-token|x-webhook-secret)\s*[=:]\s*)(?!(?:Bearer|Basic)\s)([^\s,;\'"]+)/i',
        '$1[REDACTED]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/((?:password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|auth[-_]?bearer|auth[-_]?basic|credential|private[-_]?key|dsn)[\'"]?\s*(?:=>|=|:)\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/(new\s+(?:\\\\?PDO|mysqli)\s*\([^,]+,\s*[^,]+,\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/(mysqli_connect\s*\([^,]+,\s*[^,]+,\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/(hash_hmac\s*\([^,]+,\s*[^,]+,\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/(define\s*\(\s*[\'"][^\'"]*(?:SECRET|PASSWORD|PASS|TOKEN|KEY|CREDENTIAL)[^\'"]*[\'"]\s*,\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/((?:password|pwd)=)([^\s;\'"]+)/i',
        '$1[REDACTED]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/((?:CURLOPT_USERPWD|CURLOPT_XOAUTH2_BEARER)\s*(?:,|=>)\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/((?:->|::)\s*(?:withToken|setBearerToken|withBearer)\s*\(\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/((?:->|::)\s*withBasicAuth\s*\([^,]+,\s*[\'"])([^\'"]+)([\'"]|$)/i',
        '$1[REDACTED]$3',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/',
        '[REDACTED_PRIVATE_KEY]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/\b(Bearer)\s+[A-Za-z0-9._~+\/=-]{6,}/i',
        '$1 [REDACTED]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/\b((?i:Basic)\s+)(?=[A-Za-z0-9+\/=_-]*(?:[0-9+\/=_-]|[A-Z][a-z]*[A-Z]))[A-Za-z0-9+\/=_-]{8,}/',
        '$1[REDACTED]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/\b(x-api-key|x-auth-token|x-webhook-secret)\s*:\s*[^\s\'"`,;)}\]]+/i',
        '$1: [REDACTED]',
        $cleaned
    );
    $cleaned = (string) preg_replace(
        '/\b(?:sk_live|sk_test|rk_live|rk_test|ghp|gho|ghu|xoxb|xoxp|AIza|AKIA)[A-Za-z0-9_\-]{8,}\b/',
        '[REDACTED]',
        $cleaned
    );
    return $cleaned;
}

function isSensitiveKeyName(string $name): bool
{
    return (bool) preg_match('/(password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|auth[-_]?bearer|auth[-_]?basic|credential|private[-_]?key|userpwd|xoauth2_bearer|hmac)/i', $name);
}

/**
 * Extract bounded, redacted snippet covering the starting line(s) of a node.
 *
 * @param string[] $lines 0-indexed source lines
 */
function buildExcerpt(array $lines, int $startLine, int $endLine): string
{
    $total = count($lines);
    if ($total === 0 || $startLine < 1) {
        return '';
    }
    $fromIdx = max(0, $startLine - 1);
    $toIdx = min($total - 1, max($fromIdx, min($endLine - 1, $fromIdx + 2)));
    $slice = array_slice($lines, $fromIdx, ($toIdx - $fromIdx) + 1);
    $joined = trim((string) preg_replace('/\s+/', ' ', implode(' ', $slice)));
    $redacted = redactSnippet($joined);
    if (strlen($redacted) > 220) {
        return substr($redacted, 0, 217) . '...';
    }
    return $redacted;
}

function formatNameNode(?Node $node): ?string
{
    if ($node === null) {
        return null;
    }
    if ($node instanceof Name) {
        return $node->toString();
    }
    if ($node instanceof Node\Identifier) {
        return $node->toString();
    }
    if ($node instanceof Node\NullableType) {
        return '?' . (formatNameNode($node->type) ?? 'mixed');
    }
    if ($node instanceof Node\UnionType) {
        $parts = array_map(static fn (Node $t): string => formatNameNode($t) ?? 'mixed', $node->types);
        return implode('|', $parts);
    }
    if ($node instanceof Node\IntersectionType) {
        $parts = array_map(static fn (Node $t): string => formatNameNode($t) ?? 'mixed', $node->types);
        return implode('&', $parts);
    }
    return null;
}

function formatExprSummary(?Node $expr, int $depth = 0): string
{
    if ($expr === null) {
        return 'null';
    }
    if ($depth > 5) {
        return '{expr:depth}';
    }
    if ($expr instanceof Expr\Variable) {
        return is_string($expr->name) ? '$' . $expr->name : '$var';
    }
    if ($expr instanceof Expr\PropertyFetch) {
        $obj = formatExprSummary($expr->var, $depth + 1);
        $prop = $expr->name instanceof Node\Identifier ? $expr->name->toString() : '{dyn}';
        return $obj . '->' . $prop;
    }
    if ($expr instanceof Expr\StaticPropertyFetch) {
        $cls = formatNameNode($expr->class) ?? '{dyn}';
        $prop = $expr->name instanceof Node\VarLikeIdentifier ? $expr->name->toString() : '{dyn}';
        return $cls . '::$' . $prop;
    }
    if ($expr instanceof Expr\BinaryOp\Coalesce) {
        return formatExprSummary($expr->left, $depth + 1);
    }
    if ($expr instanceof Expr\ArrayDimFetch) {
        $base = formatExprSummary($expr->var, $depth + 1);
        $key = $expr->dim instanceof Scalar\String_
            ? "'" . $expr->dim->value . "'"
            : ($expr->dim instanceof Scalar\Int_ ? (string) $expr->dim->value : 'dyn');
        return $base . '[' . $key . ']';
    }
    if ($expr instanceof Name) {
        return $expr->toString();
    }
    if ($expr instanceof Expr\ConstFetch) {
        return $expr->name->toString();
    }
    return '{expr:' . $expr->getType() . '}';
}

function extractVisibility(int $flags): string
{
    if (($flags & Stmt\Class_::MODIFIER_PRIVATE) !== 0) {
        return 'private';
    }
    if (($flags & Stmt\Class_::MODIFIER_PROTECTED) !== 0) {
        return 'protected';
    }
    return 'public';
}

function extractDocblockTags(?Doc $doc): array
{
    if ($doc === null) {
        return [];
    }
    $tags = [];
    if (preg_match_all('/@([A-Za-z_][A-Za-z0-9_\\\\\-]*)/', $doc->getText(), $matches)) {
        foreach ($matches[1] as $tag) {
            $tags[] = '@' . $tag;
            if (count($tags) >= 12) {
                break;
            }
        }
    }
    return array_values(array_unique($tags));
}

/**
 * Extract lightweight `@param` and `@var` type hints from PHPDoc.
 *
 * @return array<string, string>
 */
function extractDocblockTypes(?Doc $doc): object
{
    if ($doc === null) {
        return (object) [];
    }
    $types = [];
    $text = $doc->getText();
    if (preg_match_all('/@param\s+([\\\\A-Za-z0-9_|?&]+)\s+\$([A-Za-z_][A-Za-z0-9_]*)/', $text, $matches, PREG_SET_ORDER)) {
        foreach ($matches as $m) {
            $types[$m[2]] = $m[1];
            if (count($types) >= 12) {
                break;
            }
        }
    }
    if (preg_match('/@var\s+([\\\\A-Za-z0-9_|?&]+)/', $text, $varMatch)) {
        $types['@var'] = $varMatch[1];
    }
    return (object) $types;
}

function extractParams(array $params): array
{
    $out = [];
    foreach ($params as $param) {
        if (!$param instanceof Node\Param) {
            continue;
        }
        $name = $param->var instanceof Expr\Variable && is_string($param->var->name)
            ? $param->var->name
            : 'param';
        $out[] = [
            'name' => $name,
            'type_hint' => formatNameNode($param->type),
            'has_default' => $param->default !== null,
            'is_promoted' => $param->flags !== 0,
        ];
    }
    return $out;
}

function hasNonTrivialMethodBody(?array $stmts): bool
{
    if ($stmts === null || $stmts === []) {
        return false;
    }
    foreach ($stmts as $stmt) {
        if ($stmt instanceof Stmt\Nop) {
            continue;
        }
        if ($stmt instanceof Stmt\Return_) {
            if ($stmt->expr === null) {
                continue;
            }
            if (
                $stmt->expr instanceof Scalar
                || ($stmt->expr instanceof Expr\ConstFetch && in_array(strtolower($stmt->expr->name->toString()), ['null', 'true', 'false'], true))
                || ($stmt->expr instanceof Expr\Array_ && $stmt->expr->items === [])
            ) {
                continue;
            }
            return true;
        }
        return true;
    }
    return false;
}

final class FileAstCollector extends NodeVisitorAbstract
{
    public ?string $namespace = null;
    /** @var array<int, array<string, mixed>> */
    public array $useImports = [];
    /** @var array<int, array<string, mixed>> */
    public array $declarations = [];
    /** @var array<int, array<string, mixed>> */
    public array $functions = [];
    /** @var array<int, array<string, mixed>> */
    public array $methodCalls = [];
    public array $transactions = [];
    public array $callables = [];
    public bool $callbackLimit = false;
    /** @var array<int, array<string, mixed>> */
    public array $staticCalls = [];
    /** @var array<int, array<string, mixed>> */
    public array $functionCalls = [];
    /** @var array<int, array<string, mixed>> */
    public array $instantiations = [];
    /** @var array<int, array<string, mixed>> */
    public array $superglobalAccesses = [];
    /** @var array<int, array<string, mixed>> */
    public array $routeBranches = [];
    /** @var array<int, array<string, mixed>> */
    public array $returnStatements = [];
    /** @var array<int, array<string, mixed>> */
    public array $throwStatements = [];
    /** @var array<int, array<string, mixed>> */
    public array $catchBlocks = [];

    public int $recordCount = 0;
    public bool $truncated = false;

    /** @var string[] */
    private array $lines;
    private int $maxRecordsPerFile;
    private int $remainingGlobalBudget;

    /** @var array<int, int> */
    private array $declStack = [];
    /** @var string[] */
    private array $symbolStack = [];
    /** @var array<string, string> alias => FQN for active namespace block */
    private array $useMap = [];
    /** @var array<string, string> */
    private array $constants = [];
    /** @var array<string, string> */
    private array $localStrings = [];
    private array $outboundFlowLimits = [];
    private array $propertyClassesByDeclaration = [];
    private array $localObservers = [];
    private array $flowFunctionAliases = [];
    private array $flowDeclaredFunctions = [];
    /** @var string[] */
    private array $routePrefixStack = [];
    /** @var array<int, string|null> */
    private array $pushedPrefixByNode = [];
    /** @var string[][] */
    private array $routeMiddlewareStack = [];
    /** @var array<int, string[]> */
    private array $pushedMiddlewareByNode = [];
    /** @var array<int, string[]> */
    private array $pendingCallMiddleware = [];
    /** @var string[] */
    private array $routeGroupVarStack = [];
    /** @var string[] */
    private array $routeControllerStack = [];
    /** @var array<int, string> */
    private array $pushedControllerByNode = [];
    /** @var array<int, string> */
    private array $pendingGroupClosureVar = [];
    /** @var array<int, string> */
    private array $pushedGroupVarByNode = [];
    /** @var array<string, bool> */
    private array $seenReturnSummary = [];

    /**
     * @param string[] $lines
     */
    public function __construct(array $lines, int $maxRecordsPerFile, int $remainingGlobalBudget)
    {
        $this->lines = $lines;
        $this->maxRecordsPerFile = $maxRecordsPerFile;
        $this->remainingGlobalBudget = $remainingGlobalBudget;
    }

    private function canRecord(): bool
    {
        if ($this->recordCount >= $this->maxRecordsPerFile || $this->recordCount >= $this->remainingGlobalBudget) {
            $this->truncated = true;
            return false;
        }
        $this->recordCount++;
        return true;
    }

    private function currentSymbol(): ?string
    {
        if ($this->symbolStack === []) {
            return null;
        }
        return end($this->symbolStack) ?: null;
    }

    private function currentRoutePrefix(): ?string
    {
        if ($this->routePrefixStack === []) {
            return null;
        }
        $combined = '';
        foreach ($this->routePrefixStack as $part) {
            $partTrim = '/' . trim($part, '/');
            if ($partTrim !== '/') {
                $combined .= $partTrim;
            }
        }
        return $combined !== '' ? $combined : null;
    }

    /**
     * @return string[]
     */
    private function currentRouteMiddlewares(): array
    {
        if ($this->routeMiddlewareStack === []) {
            return [];
        }
        $merged = [];
        foreach ($this->routeMiddlewareStack as $layer) {
            foreach ($layer as $mw) {
                if ($mw !== '' && !in_array($mw, $merged, true)) {
                    $merged[] = $mw;
                }
            }
        }
        return array_slice($merged, 0, 12);
    }

    /**
     * Extract string or array-of-strings middleware names from AST call arguments.
     *
     * @param Node\Arg[] $args
     * @return string[]
     */
    private function extractMiddlewareListFromArgs(array $args): array
    {
        $items = [];
        foreach ($args as $arg) {
            if (!$arg instanceof Node\Arg) {
                continue;
            }
            $val = $arg->value;
            if ($val instanceof Expr\Array_) {
                foreach ($val->items as $item) {
                    if (!$item instanceof Node\ArrayItem) {
                        continue;
                    }
                    $res = $this->resolveStringExpr($item->value);
                    if (is_string($res['val']) && $res['val'] !== '') {
                        $items[] = $res['val'];
                    }
                }
            } else {
                $res = $this->resolveStringExpr($val);
                if (is_string($res['val']) && $res['val'] !== '') {
                    $items[] = $res['val'];
                }
            }
            if (count($items) >= 12) {
                break;
            }
        }
        return array_values(array_unique(array_slice($items, 0, 12)));
    }

    /**
     * Extract group options (`prefix`, `middleware`) and bind any group closure parameter name.
     *
     * @param Node\Arg[] $args
     * @return string[] middlewares declared inside group array options
     */
    private function inspectGroupArgs(array $args): array
    {
        $mws = [];
        foreach ($args as $arg) {
            if (!$arg instanceof Node\Arg) {
                continue;
            }
            if ($arg->value instanceof Expr\Closure || $arg->value instanceof Expr\ArrowFunction) {
                $params = $arg->value->params;
                if ($params !== [] && $params[0]->var instanceof Expr\Variable && is_string($params[0]->var->name)) {
                    $this->pendingGroupClosureVar[spl_object_id($arg->value)] = '$' . $params[0]->var->name;
                }
            } elseif ($arg->value instanceof Expr\Array_) {
                foreach ($arg->value->items as $item) {
                    if (!$item instanceof Node\ArrayItem || $item->key === null) {
                        continue;
                    }
                    $kRes = $this->resolveStringExpr($item->key);
                    if (is_string($kRes['val']) && strtolower($kRes['val']) === 'middleware') {
                        if ($item->value instanceof Expr\Array_) {
                            foreach ($item->value->items as $mwItem) {
                                if ($mwItem instanceof Node\ArrayItem) {
                                    $vRes = $this->resolveStringExpr($mwItem->value);
                                    if (is_string($vRes['val']) && $vRes['val'] !== '') {
                                        $mws[] = $vRes['val'];
                                    }
                                }
                            }
                        } else {
                            $vRes = $this->resolveStringExpr($item->value);
                            if (is_string($vRes['val']) && $vRes['val'] !== '') {
                                $mws[] = $vRes['val'];
                            }
                        }
                    }
                }
            }
        }
        return array_values(array_unique(array_slice($mws, 0, 12)));
    }

    /**
     * Check whether the root receiver variable matches an active route group closure parameter.
     */
    private function isActiveGroupRouterReceiver(Node $expr): bool
    {
        if ($this->routeGroupVarStack === []) {
            return false;
        }
        $cur = $expr;
        $hops = 0;
        while ($cur instanceof Expr\MethodCall && $hops < 8) {
            $cur = $cur->var;
            $hops++;
        }
        if ($cur instanceof Expr\Variable && is_string($cur->name)) {
            return in_array('$' . $cur->name, $this->routeGroupVarStack, true);
        }
        return false;
    }

    private function resolveClassRef(string $raw): string
    {
        $trimmed = ltrim($raw, '\\');
        if (str_starts_with($raw, '\\')) {
            return $trimmed;
        }
        $parts = explode('\\', $trimmed, 2);
        $head = strtolower($parts[0]);
        if (isset($this->useMap[$head])) {
            $base = $this->useMap[$head];
            return count($parts) === 2 ? $base . '\\' . $parts[1] : $base;
        }
        return $raw;
    }

    /**
     * Resolve static literals, Class::class (with use-imports), bounded constants,
     * same-scope literal variables, and concatenations cleanly.
     *
     * @return array{val: string|null, from_local: bool, is_dynamic: bool}
     */
    private function resolveStringExpr(?Node $expr, int $depth = 0): array
    {
        if ($expr === null || $depth > 4) {
            return ['val' => null, 'from_local' => false, 'is_dynamic' => $expr !== null];
        }
        if ($expr instanceof Expr\BinaryOp\Coalesce) {
            return $this->resolveStringExpr($expr->left, $depth + 1);
        }
        if ($expr instanceof Expr\Cast) {
            return $this->resolveStringExpr($expr->expr, $depth + 1);
        }
        if ($expr instanceof Scalar\String_) {
            $val = redactSnippet($expr->value);
            if (strlen($val) > 300) {
                $val = substr($val, 0, 297) . '...';
            }
            return ['val' => $val, 'from_local' => false, 'is_dynamic' => false];
        }
        if ($expr instanceof Scalar\Encapsed) {
            $buf = '';
            foreach ($expr->parts as $part) {
                if ($part instanceof Node\InterpolatedStringPart) {
                    $buf .= $part->value;
                } else {
                    $buf .= '{' . ltrim(formatExprSummary($part), '$') . '}';
                }
            }
            $buf = redactSnippet($buf);
            if (strlen($buf) > 300) {
                $buf = substr($buf, 0, 297) . '...';
            }
            return ['val' => $buf, 'from_local' => false, 'is_dynamic' => true];
        }
        if ($expr instanceof Expr\ClassConstFetch) {
            $cls = formatNameNode($expr->class);
            $const = $expr->name instanceof Node\Identifier ? $expr->name->toString() : null;
            if ($cls !== null && $const !== null) {
                $resolvedCls = $this->resolveClassRef($cls);
                $constKey = $resolvedCls . '::' . $const;
                if ($const !== 'class' && isset($this->constants[$constKey])) {
                    return ['val' => $this->constants[$constKey], 'from_local' => true, 'is_dynamic' => false];
                }
                if ($const !== 'class' && isset($this->constants['self::' . $const])) {
                    return ['val' => $this->constants['self::' . $const], 'from_local' => true, 'is_dynamic' => false];
                }
                return ['val' => $resolvedCls . '::' . $const, 'from_local' => false, 'is_dynamic' => false];
            }
            return ['val' => null, 'from_local' => false, 'is_dynamic' => true];
        }
        if ($expr instanceof Expr\ConstFetch) {
            $cName = $expr->name->toString();
            if (isset($this->constants[$cName])) {
                return ['val' => $this->constants[$cName], 'from_local' => true, 'is_dynamic' => false];
            }
            return ['val' => $cName, 'from_local' => false, 'is_dynamic' => false];
        }
        if ($expr instanceof Expr\Variable && is_string($expr->name)) {
            $vName = $expr->name;
            if (isset($this->localStrings[$vName])) {
                return ['val' => $this->localStrings[$vName], 'from_local' => true, 'is_dynamic' => false];
            }
            return ['val' => null, 'from_local' => false, 'is_dynamic' => true];
        }
        if ($expr instanceof Expr\BinaryOp\Concat) {
            $left = $this->resolveStringExpr($expr->left, $depth + 1);
            $right = $this->resolveStringExpr($expr->right, $depth + 1);
            if ($left['val'] !== null && $right['val'] !== null) {
                $joined = redactSnippet($left['val'] . $right['val']);
                if (strlen($joined) > 300) {
                    $joined = substr($joined, 0, 297) . '...';
                }
                return [
                    'val' => $joined,
                    'from_local' => $left['from_local'] || $right['from_local'],
                    'is_dynamic' => $left['is_dynamic'] || $right['is_dynamic'],
                ];
            }
            if ($left['val'] !== null && $right['val'] === null) {
                return ['val' => $left['val'] . '{dyn}', 'from_local' => true, 'is_dynamic' => true];
            }
            if ($left['val'] === null && $right['val'] !== null) {
                return ['val' => '{dyn}' . $right['val'], 'from_local' => true, 'is_dynamic' => true];
            }
            return ['val' => null, 'from_local' => false, 'is_dynamic' => true];
        }
        return ['val' => null, 'from_local' => false, 'is_dynamic' => true];
    }

    /**
     * Extract array string/const keys and key-value pairs (redacted).
     *
     * @return array{keys: string[], kv: array<string, string>, items: string[]}
     */
    private function extractArrayData(Expr\Array_ $arr): array
    {
        $keys = [];
        $kv = [];
        $items = [];
        foreach ($arr->items as $item) {
            if (!$item instanceof Node\ArrayItem) {
                continue;
            }
            $keyStr = null;
            if ($item->key instanceof Scalar\String_) {
                $keyStr = $item->key->value;
            } elseif ($item->key instanceof Expr\ConstFetch) {
                $keyStr = $item->key->name->toString();
            }
            if ($keyStr !== null && count($keys) < 32) {
                $keys[] = $keyStr;
            }

            $valStr = null;
            $resolved = $this->resolveStringExpr($item->value);
            if ($resolved['val'] !== null) {
                $valStr = $resolved['val'];
            } elseif ($item->value instanceof Scalar\Int_ || $item->value instanceof Scalar\Float_) {
                $valStr = (string) $item->value->value;
            } elseif ($item->value instanceof Expr\Array_) {
                $sub = $this->extractArrayData($item->value);
                if ($sub['items'] !== []) {
                    $valStr = 'array(' . implode(',', array_slice($sub['items'], 0, 6)) . ')';
                } elseif ($sub['kv'] !== []) {
                    $pairs = [];
                    foreach (array_slice($sub['kv'], 0, 6, true) as $sk => $sv) {
                        $pairs[] = $sk . '=' . $sv;
                    }
                    $valStr = 'array{' . implode(',', $pairs) . '}';
                }
            }

            if ($valStr !== null) {
                if ($keyStr !== null && count($kv) < 24) {
                    $kv[$keyStr] = isSensitiveKeyName($keyStr) ? '[REDACTED]' : redactSnippet($valStr);
                }
                if (count($items) < 10) {
                    $items[] = ($keyStr !== null && isSensitiveKeyName($keyStr)) ? '[REDACTED]' : redactSnippet($valStr);
                }
            }
        }
        return [
            'keys' => array_values(array_unique($keys)),
            'kv' => $kv,
            'items' => $items,
        ];
    }

    /**
     * @param Node\AttributeGroup[] $attrGroups
     */
    private function extractAttributes(array $attrGroups): array
    {
        $attrs = [];
        foreach ($attrGroups as $group) {
            if (!$group instanceof Node\AttributeGroup) {
                continue;
            }
            foreach ($group->attrs as $attr) {
                $strArgs = [];
                $namedArgs = [];
                foreach ($attr->args as $idx => $arg) {
                    $valSummary = null;
                    $resolved = $this->resolveStringExpr($arg->value);
                    if ($resolved['val'] !== null) {
                        $valSummary = $resolved['val'];
                    } elseif ($arg->value instanceof Expr\Array_) {
                        $arr = $this->extractArrayData($arg->value);
                        if ($arr['items'] !== []) {
                            $valSummary = 'array(' . implode(',', $arr['items']) . ')';
                        }
                    }
                    if ($valSummary !== null) {
                        if (count($strArgs) < 8) {
                            $strArgs[] = $valSummary;
                        }
                        $argKey = $arg->name instanceof Node\Identifier ? $arg->name->toString() : (string) $idx;
                        $namedArgs[$argKey] = $valSummary;
                    }
                }
                $attrs[] = [
                    'name' => $this->resolveClassRef($attr->name->toString()),
                    'str_args' => $strArgs,
                    'named_args' => (object) $namedArgs,
                    'line_start' => max(1, $attr->getStartLine()),
                    'line_end' => max(1, $attr->getEndLine()),
                ];
            }
        }
        return $attrs;
    }

    /**
     * Inspect call arguments cleanly while scrubbing potentially sensitive literal arguments.
     *
     * @param Node\Arg[] $args
     */
    private function summarizeCallArgs(array $args, string $callTarget, ?int $redactFromIdx = null): array
    {
        $allStr = [];
        $arrayKeys = [];
        $arrayKv = [];
        $hasDynamic = false;
        $resolvedFromLocal = false;

        $shortTarget = str_contains($callTarget, '::') ? substr($callTarget, (int) strpos($callTarget, '::') + 2) : $callTarget;
        if ($redactFromIdx === null && preg_match('/^(?:withToken|withBasicAuth|setBearerToken|withBearer)$/i', $shortTarget)) {
            $redactFromIdx = 0;
        }

        foreach ($args as $idx => $arg) {
            if (!$arg instanceof Node\Arg) {
                $hasDynamic = true;
                continue;
            }
            $val = $arg->value;
            if ($val instanceof Expr\Cast) {
                $val = $val->expr;
            }
            if ($val instanceof Expr\BinaryOp\Coalesce) {
                $val = $val->left;
            }

            if ($val instanceof Scalar\Int_ || $val instanceof Scalar\Float_) {
                $allStr[] = (string) $val->value;
                continue;
            }

            if ($val instanceof Expr\ArrayDimFetch) {
                $allStr[] = formatExprSummary($val);
                continue;
            }

            if ($val instanceof Expr\Array_) {
                $arrData = $this->extractArrayData($val);
                if ($arrData['keys'] !== []) {
                    $arrayKeys = array_values(array_unique(array_merge($arrayKeys, $arrData['keys'])));
                }
                foreach ($arrData['kv'] as $k => $v) {
                    if (count($arrayKv) < 24) {
                        $arrayKv[$k] = $v;
                    }
                }
                if ($arrData['items'] !== []) {
                    $allStr[] = 'array(' . implode(',', array_slice($arrData['items'], 0, 6)) . ')';
                } else {
                    $allStr[] = $arrData['keys'] !== [] ? 'array[' . implode(',', array_slice($arrData['keys'], 0, 8)) . ']' : 'array[]';
                }
                continue;
            }

            $resolved = $this->resolveStringExpr($val);
            if ($resolved['val'] !== null) {
                $lit = $resolved['val'];
                if ($redactFromIdx !== null && $idx >= $redactFromIdx) {
                    $lit = '[REDACTED]';
                } elseif (isSensitiveKeyName($callTarget) && $idx >= 1) {
                    $lit = '[REDACTED]';
                } else {
                    $lit = redactSnippet($lit);
                }
                if (strlen($lit) > 300) {
                    $lit = substr($lit, 0, 297) . '...';
                }
                $allStr[] = $lit;
                if ($resolved['from_local']) {
                    $resolvedFromLocal = true;
                }
                if ($resolved['is_dynamic']) {
                    $hasDynamic = true;
                }
            } else {
                $hasDynamic = true;
            }

            if (count($allStr) >= 8) {
                break;
            }
        }

        return [
            'arg_count' => count($args),
            'first_str_arg' => $allStr[0] ?? null,
            'second_str_arg' => $allStr[1] ?? null,
            'all_str_args' => $allStr,
            'array_keys' => array_slice($arrayKeys, 0, 16),
            'array_kv' => (object) $arrayKv,
            'has_dynamic_arg' => $hasDynamic,
            'resolved_from_local' => $resolvedFromLocal,
        ];
    }

    /** Route paths have a fixed argument position, independent of the handler expression. */
    private function literalRoutePath(array $args, string $method): ?string
    {
        $index = match (strtolower($method)) {
            'map', 'match' => 1,
            'get', 'post', 'put', 'patch', 'delete', 'options', 'head', 'any' => 0,
            default => null,
        };
        if ($index === null) {
            return null;
        }
        $path = $args[$index] ?? null;
        if (!$path instanceof Node\Arg || $path->unpack || $path->name !== null
            || !$path->value instanceof Scalar\String_ || strlen($path->value->value) > 300) {
            return null;
        }
        if ($index === 1 && (!($args[0] ?? null) instanceof Node\Arg
            || $args[0]->unpack || $args[0]->name !== null)) {
            return null;
        }
        return redactSnippet($path->value->value);
    }

    /** Attach facts to the precise call node, before the visitor serializes it. */
    private function markRequestFlow(Stmt\ClassMethod $method, array $params): void
    {
        $stmts = $method->stmts ?? [];
        $first = $stmts[0] ?? null;
        $expr = $first instanceof Stmt\Expression || $first instanceof Stmt\Return_ ? $first->expr : null;
        $assignment = $expr instanceof Expr\Assign ? $expr : null;
        $call = $assignment ? $assignment->expr : $expr;
        $types = array_column($params, 'type_hint', 'name');
        $this->markUpstreamStatusChecks($stmts, $types);
        if ($call instanceof Expr\MethodCall || $call instanceof Expr\StaticCall) {
            $body = $call->args[1]->value ?? null;
            if ($body instanceof Expr\Variable && is_string($body->name)) {
                $pos = array_search($body->name, array_column($params, 'name'), true);
                if ($pos !== false) {
                    $call->setAttribute('payload_param', $pos);
                }
            }
            $next = $stmts[1] ?? null;
            $result = $next instanceof Stmt\Return_ ? $next->expr : null;
            if ($assignment && $assignment->var instanceof Expr\Variable && is_string($assignment->var->name)
                && $result instanceof Expr\MethodCall && $result->var instanceof Expr\Variable
                && $result->var->name === $assignment->var->name && $result->name instanceof Node\Identifier
                && strtolower($result->name->toString()) === 'json') {
                $call->setAttribute('json_line', $result->getStartLine());
            }
        }
        // One unmodified, type-bound call from a single return expression.
        if (count($stmts) !== 1 || !$first instanceof Stmt\Return_) {
            return;
        }
        $calls = (new \PhpParser\NodeFinder())->findInstanceOf([$first->expr], Expr\MethodCall::class);
        foreach ($calls as $candidate) {
            if (!$candidate->var instanceof Expr\Variable || !is_string($candidate->var->name)
                || !$candidate->name instanceof Node\Identifier) {
                continue;
            }
            $type = $types[$candidate->var->name] ?? null;
            foreach ($candidate->args as $pos => $arg) {
                $only = $arg instanceof Node\Arg && !$arg->name && !$arg->unpack ? $arg->value : null;
                if (!$type || !$only instanceof Expr\MethodCall || !$only->name instanceof Node\Identifier
                    || strtolower($only->name->toString()) !== 'only' || !$only->var instanceof Expr\Variable
                    || !is_string($only->var->name) || strtolower($types[$only->var->name] ?? '') !== 'illuminate\http\request') {
                    continue;
                }
                $array = $only->args[0]->value ?? null;
                if ($array instanceof Expr\Array_) {
                    $fields = [];
                    foreach (array_slice($array->items, 0, 64) as $item) {
                        if (!$item || $item->key || !$item->value instanceof Scalar\String_) {
                            continue 2;
                        }
                        $fields[] = substr(redactSnippet($item->value->value), 0, 100);
                    }
                    $candidate->setAttribute('forwarded', ['target' => $type . '::' . $candidate->name->toString(),
                        'position' => $pos, 'fields' => $fields]);
                }
            }
        }
    }

    private function startOutboundFlow(array $stmts, array $params, ?string $methodClass = null): void
    {
        $flow = new OutboundFlow($this->resolveFlowClass(...), $this->urlConfigKey(...),
            $this->isFlowFunction(...), $this->httpProperties(), $methodClass);
        $this->outboundFlowLimits[] = $flow->analyse($stmts, $params);
    }

    public function primeFlowFunctions(array $statements): void
    {
        $this->flowFunctionAliases = [];
        $this->flowDeclaredFunctions = [];
        foreach ($statements as $statement) {
            if ($statement instanceof Stmt\Function_) {
                $this->flowDeclaredFunctions[strtolower($statement->name->toString())] = true;
            } elseif ($statement instanceof Stmt\Use_ || $statement instanceof Stmt\GroupUse) {
                $prefix = $statement instanceof Stmt\GroupUse ? $statement->prefix->toString() . '\\' : '';
                foreach ($statement->uses as $use) {
                    if ($this->importKind($statement, $use) === 'function') {
                        $this->flowFunctionAliases[strtolower($use->getAlias()->toString())]
                            = strtolower($prefix . $use->name->toString());
                    }
                }
            }
        }
    }

    private function importKind(Stmt\Use_|Stmt\GroupUse $statement, Node\UseItem $use): string
    {
        return match ($use->type ?: $statement->type) {
            Stmt\Use_::TYPE_FUNCTION => 'function',
            Stmt\Use_::TYPE_CONSTANT => 'constant',
            default => 'normal',
        };
    }

    private function isFlowFunction(Name $name, string $expected): bool
    {
        $raw = strtolower($name->toString());
        if ($name instanceof Name\FullyQualified) {
            return $raw === $expected;
        }
        if ($name instanceof Name\Relative || isset($this->flowDeclaredFunctions[$raw])) {
            return false;
        }
        return ($this->flowFunctionAliases[$raw] ?? $raw) === $expected;
    }

    private function resolveFlowClass(Name $name): ?string
    {
        $raw = $name->toString();
        if (in_array(strtolower($raw), ['self', 'parent', 'static'], true)) {
            return null;
        }
        if ($name instanceof Name\FullyQualified) {
            return $raw;
        }
        $head = strtolower(explode('\\', $raw, 2)[0]);
        if (!$name instanceof Name\Relative && isset($this->useMap[$head])) {
            return $this->resolveClassRef($raw);
        }
        return $this->namespace ? $this->namespace . '\\' . $raw : $raw;
    }

    private function httpProperties(): array
    {
        $index = end($this->declStack);
        return $index === false ? [] : array_filter($this->propertyClassesByDeclaration[$index],
            static fn (string $type): bool => strtolower($type) === 'illuminate\http\client\factory');
    }

    private function receiverRootClass(Expr $receiver): ?string
    {
        for ($hops = 0; $receiver instanceof Expr\MethodCall && $hops < 12; $hops++) {
            $receiver = $receiver->var;
        }
        if ($receiver instanceof Expr\New_ && $receiver->class instanceof Name) {
            return $this->resolveFlowClass($receiver->class);
        }
        $index = end($this->declStack);
        if ($index !== false && $receiver instanceof Expr\PropertyFetch
            && $receiver->name instanceof Node\Identifier && $receiver->var instanceof Expr\Variable
            && $receiver->var->name === 'this') {
            return $this->propertyClassesByDeclaration[$index][$receiver->name->toString()] ?? null;
        }
        return null;
    }

    /** Link a local response status comparison to a call on an unmodified typed parameter. */
    private function markUpstreamStatusChecks(array $stmts, array $types): void
    {
        $finder = new \PhpParser\NodeFinder();
        foreach ($stmts as $i => $stmt) {
            $assign = $stmt instanceof Stmt\Expression ? $stmt->expr : null;
            if (!$assign instanceof Expr\Assign || !$assign->var instanceof Expr\Variable
                || !is_string($assign->var->name)) {
                continue;
            }
            $call = $assign->expr;
            if (!$call instanceof Expr\MethodCall || !$call->name instanceof Node\Identifier) {
                continue;
            }
            $receiver = $call->var;
            $class = $receiver instanceof Expr\PropertyFetch ? $this->receiverRootClass($receiver) : null;
            if ($receiver instanceof Expr\Variable && is_string($receiver->name)) {
                $class = $types[$receiver->name] ?? null;
            }
            if (!$class || $finder->findFirst(array_slice($stmts, 0, $i),
                fn (Node $node) => $node instanceof Expr\Variable
                    && (!is_string($node->name) || $node->name === ($receiver instanceof Expr\Variable
                        ? $receiver->name : 'this') || $node->name === $assign->var->name))) {
                continue;
            }
            $target = $class.'::'.$call->name->toString();
            $guardIndex = $i + 1;
            $responsePreviouslyUsed = $finder->findFirst(array_slice($stmts, 0, $i),
                fn (Node $node) => $node instanceof Expr\Variable
                    && (!is_string($node->name) || $node->name === $assign->var->name));
            if (!$responsePreviouslyUsed) {
                while ($guardIndex < count($stmts) && $this->canSkipResponseAssignment(
                    $stmts[$guardIndex], $assign->var->name, $finder
                )) {
                    $guardIndex++;
                }
            }
            // A resolved private void call with plain by-value arguments cannot
            // rebind the local variable. Do not assume the object is immutable.
            $next = $stmts[$guardIndex] ?? null;
            $observer = $next instanceof Stmt\Expression ? $next->expr : null;
            $index = end($this->declStack);
            if ($index !== false && $observer instanceof Expr\MethodCall
                && $observer->var instanceof Expr\Variable && $observer->var->name === 'this'
                && $observer->name instanceof Node\Identifier
                && ($this->localObservers[$index][strtolower($observer->name->toString())] ?? null)
                    === count($observer->args)) {
                $seen = 0;
                foreach ($observer->args as $arg) {
                    if (!$arg instanceof Node\Arg || $arg->unpack || $arg->byRef || $arg->name
                        || !$arg->value instanceof Expr\Variable || !is_string($arg->value->name)) {
                        $seen = -1;
                        break;
                    }
                    $seen += (int) ($arg->value->name === $assign->var->name);
                }
                if ($seen === 1) {
                    $next = $stmts[++$guardIndex] ?? null;
                }
            }
            // A direct response proxy owns the upstream status even without a literal code.
            $proxy = $next instanceof Stmt\Return_ ? $next->expr : null;
            if ($proxy instanceof Expr\MethodCall && $proxy->name instanceof Node\Identifier
                && strtolower($proxy->name->toString()) === 'json'
                && $proxy->var instanceof Expr\FuncCall && $proxy->var->name instanceof Name
                && strtolower($proxy->var->name->toString()) === 'response') {
                $status = $proxy->args[1]->value ?? null;
                if ($this->isStatusRead($status, $assign->var->name)) {
                    $status->setAttribute('upstream_status_check', ['target_symbol' => $target]);
                }
            }
            if (!$next instanceof Stmt\If_) {
                continue;
            }
            // Consecutive throw guards cannot replace the response on the normal path.
            while (!$next->else && !$next->elseifs && count($next->stmts) === 1
                && $next->stmts[0] instanceof Stmt\Expression && $next->stmts[0]->expr instanceof Expr\Throw_
                && $next->cond instanceof Expr\BinaryOp\Identical
                && $this->isStatusRead($next->cond->left, $assign->var->name)
                && $next->cond->right instanceof Scalar\Int_ && $next->cond->right->value >= 400
                && $next->cond->right->value <= 599 && ($stmts[$guardIndex + 1] ?? null) instanceof Stmt\If_) {
                $next->cond->left->setAttribute('upstream_status_check', [
                    'target_symbol' => $target, 'status_code' => $next->cond->right->value,
                ]);
                $next = $stmts[++$guardIndex];
            }
            $check = $next->cond;
            while ($check instanceof Expr\BinaryOp\BooleanOr || $check instanceof Expr\BinaryOp\BooleanAnd) {
                $check = $check->left;
            }
            if (!$check instanceof Expr\BinaryOp\Identical && !$check instanceof Expr\BinaryOp\NotIdentical) {
                continue;
            }
            [$status, $code] = $check->left instanceof Scalar\Int_
                ? [$check->right, $check->left] : [$check->left, $check->right];
            if ($this->isStatusRead($status, $assign->var->name)
                && $code instanceof Scalar\Int_ && $code->value >= 100 && $code->value <= 599) {
                $continuation = $check instanceof Expr\BinaryOp\NotIdentical
                    && ($check === $next->cond || ($next->cond instanceof Expr\BinaryOp\BooleanOr
                        && $next->cond->left === $check))
                    && !$next->else && !$next->elseifs && end($next->stmts) instanceof Stmt\Return_
                    ? $this->continuationClient($stmts, $guardIndex + 1, $types, $finder) : null;
                $facts = ['target_symbol' => $target, 'status_code' => $code->value,
                    'continuation_client_symbol' => $continuation];
                $exit = $next->stmts[0] ?? null;
                if ($check instanceof Expr\BinaryOp\NotIdentical && !$next->else && !$next->elseifs
                    && count($next->stmts) === 1 && $exit instanceof Stmt\Return_
                    && $exit->expr instanceof Expr\ConstFetch
                    && strtolower($exit->expr->name->toString()) === 'false') {
                    $first = $next->cond;
                    $terms = [];
                    while ($first instanceof Expr\BinaryOp\BooleanOr && count($terms) < 8) {
                        $terms[] = $first->right;
                        $first = $first->left;
                    }
                    if ($first === $check && ($code->value !== 204 || !$terms)) {
                        $facts['rejects_other_status'] = true;
                        $facts['guard_end'] = $next->getEndLine();
                        foreach (array_reverse($terms) as $term) {
                            $read = null;
                            if ($term instanceof Expr\BooleanNot && $term->expr instanceof Expr\FuncCall
                                && $term->expr->name instanceof Name && $this->isFlowFunction($term->expr->name, 'is_string')
                                && count($term->expr->args) === 1) {
                                $read = $term->expr->args[0]->value ?? null;
                            } elseif ($term instanceof Expr\BinaryOp\Identical
                                && $term->right instanceof Scalar\String_ && $term->right->value === ''
                                && $term->left instanceof Expr\FuncCall && $term->left->name instanceof Name
                                && $this->isFlowFunction($term->left->name, 'trim') && count($term->left->args) === 1) {
                                $read = $term->left->args[0]->value ?? null;
                            } elseif ($term instanceof Expr\BinaryOp\NotIdentical
                                && $term->right instanceof Expr\PropertyFetch && $term->right->var instanceof Expr\Variable
                                && $term->right->name instanceof Node\Identifier) {
                                $read = $term->left;
                            }
                            if (!$read instanceof Expr\MethodCall || !$read->var instanceof Expr\Variable
                                || $read->var->name !== $assign->var->name || !$read->name instanceof Node\Identifier
                                || strtolower($read->name->toString()) !== 'json' || count($read->args) !== 1
                                || !(($key = $read->args[0]->value ?? null) instanceof Scalar\String_)
                                || !preg_match('/^[a-zA-Z_]\w{0,63}$/D', $key->value) || isSensitiveKeyName($key->value)) {
                                break;
                            }
                            $facts['checked_json_fields'][] = $key->value;
                        }
                    }
                }
                $status->setAttribute('upstream_status_check', $facts);
            }
        }
    }

    /** Ignore local bookkeeping that cannot alias or replace the response variable. */
    private function canSkipResponseAssignment(Stmt $stmt, string $name, \PhpParser\NodeFinder $finder): bool
    {
        $assign = $stmt instanceof Stmt\Expression ? $stmt->expr : null;
        if (!$assign instanceof Expr\Assign) {
            return false;
        }
        $destination = $assign->var;
        if ($destination instanceof Expr\List_ || $destination instanceof Expr\Array_) {
            foreach ($destination->items as $item) {
                if ($item !== null && ($item->byRef || $item->unpack || $item->key !== null
                    || !$item->value instanceof Expr\Variable || !is_string($item->value->name)
                    || $item->value->name === $name)) {
                    return false;
                }
            }
        } elseif (!$destination instanceof Expr\Variable || !is_string($destination->name)
            || $destination->name === $name) {
            return false;
        }
        $value = $assign->expr;
        if ($value instanceof Expr\Array_) {
            foreach ($value->items as $item) {
                if ($item === null || $item->byRef || $item->unpack) {
                    return false;
                }
                $read = $item->value;
                $literalKey = $item->key === null || $item->key instanceof Scalar\String_;
                if ($literalKey && $read instanceof Expr\MethodCall && $read->name instanceof Node\Identifier
                    && in_array(strtolower($read->name->toString()), ['status', 'json'], true)
                    && !$read->args && $read->var instanceof Expr\Variable && $read->var->name === $name) {
                    continue;
                }
                if ($finder->findFirst($item, fn (Node $node) => $node instanceof Expr\Variable
                    && (!is_string($node->name) || $node->name === $name))) {
                    return false;
                }
            }
            return true;
        }
        return !$finder->findFirst($value, fn (Node $node) => $node instanceof Expr\Variable
            && (!is_string($node->name) || $node->name === $name));
    }

    private function isStatusRead(?Expr $expr, string $name): bool
    {
        return $expr instanceof Expr\MethodCall && $expr->name instanceof Node\Identifier
            && strtolower($expr->name->toString()) === 'status' && !$expr->args
            && $expr->var instanceof Expr\Variable && $expr->var->name === $name;
    }

    private function continuationClient(array $stmts, int $start, array $types, \PhpParser\NodeFinder $finder): ?string
    {
        for ($i = $start; $i < count($stmts); $i++) {
            $stmt = $stmts[$i];
            if (!$stmt instanceof Stmt\Expression) {
                break;
            }
            $call = $stmt->expr instanceof Expr\Assign ? $stmt->expr->expr : $stmt->expr;
            if (!$call instanceof Expr\MethodCall || !$call->name instanceof Node\Identifier
                || !$call->var instanceof Expr\Variable || !is_string($call->var->name)
                || !isset($types[$call->var->name])) {
                continue;
            }
            if (!$finder->findFirst(array_slice($stmts, 0, $i),
                fn (Node $node) => $node instanceof Expr\Variable
                    && (!is_string($node->name) || $node->name === $call->var->name))) {
                return $types[$call->var->name].'::'.$call->name->toString();
            }
        }
        return null;
    }

    private function urlConfigKey(?Expr $base): ?string
    {
        if ($base instanceof Expr\FuncCall && $base->name instanceof Name
            && $this->isFlowFunction($base->name, 'config')
            && count($base->args) === 1 && ($base->args[0]->value ?? null) instanceof Scalar\String_
            && $base->args[0]->name === null && !$base->args[0]->unpack
            && preg_match('/^[A-Za-z0-9_.-]{1,200}$/D', $base->args[0]->value->value)
            && !isSensitiveKeyName($base->args[0]->value->value)) {
            return $base->args[0]->value->value;
        }
        return null;
    }

    private function outboundFacts(Expr\MethodCall|Expr\StaticCall $call): array
    {
        if (($verb = $call->getAttribute('guzzle_verb')) !== null
            && ($flow = $call->getAttribute('outbound_flow')) !== null) {
            unset($flow['bearer'], $flow['config_key']);
            return ['outbound' => [
                'transport' => 'guzzle', 'effective_method' => $verb, 'flow' => $flow,
                'headers' => array_keys((array) $flow['header_sources']),
            ]];
        }
        $methods = ['get','post','put','patch','delete','head'];
        if (!$call->name instanceof Node\Identifier || !in_array(strtolower($call->name->toString()), $methods, true)) {
            return [];
        }
        $root = $call;
        $hops = 0;
        while (($root instanceof Expr\MethodCall || $root instanceof Expr\StaticCall) && ++$hops <= 12) {
            $receiver = $root instanceof Expr\MethodCall ? $root->var : null;
            $injected = $call->getAttribute('resolved_builder') || $receiver instanceof Expr\PropertyFetch && $receiver->name instanceof Node\Identifier
                && $receiver->var instanceof Expr\Variable && $receiver->var->name === 'this'
                && isset($this->httpProperties()[$receiver->name->toString()]);
            if ($root instanceof Expr\StaticCall || $injected) {
                if (!$injected && (!$root->class instanceof Name
                    || strtolower($this->resolveFlowClass($root->class) ?? '') !== 'illuminate\support\facades\http')) {
                    return [];
                }
                $body = $call->args[1]->value ?? null;
                $exhausted = end($this->outboundFlowLimits);
                if (!$call->hasAttribute('outbound_flow') && $this->outboundFlowLimits === []) {
                    $analysis = new OutboundFlow($this->resolveFlowClass(...), $this->urlConfigKey(...),
                        $this->isFlowFunction(...));
                    $exhausted = $analysis->analyse([new Stmt\Expression($call)], []);
                }
                $flow = $call->getAttribute('outbound_flow') ?? OutboundFlow::unknown(
                    $exhausted ? 'flow_budget_exhausted' : 'unsupported_control_flow');
                if ($call->hasAttribute('receiver_url') && in_array('unresolved_url_expression', $flow['uncertainty'], true)) {
                    $flow['receiver_url']=$call->getAttribute('receiver_url');
                    $flow['guard_info']=$call->getAttribute('guard_info');
                }
                $configKey = $flow['config_key'];
                $headers = array_map(static fn ($name) => implode('-', array_map(
                    static fn ($part) => in_array($part, ['id', 'api'], true) ? strtoupper($part) : ucfirst($part),
                    explode('-', $name))), array_keys((array) $flow['header_sources']));
                $bearer = $flow['bearer'];
                unset($flow['config_key'], $flow['bearer']);
                return ['outbound' => ['headers' => $headers, 'bearer' => $bearer,
                    'flow' => $flow, 'payload_param' => $call->getAttribute('payload_param'),
                    'target_config_key' => $configKey,
                    'fields' => $body instanceof Expr\Array_ ? $this->extractArrayData($body)['keys'] : [],
                    'json_line' => $call->getAttribute('json_line')]];
            }
            $root = $root->var;
        }
        return [];
    }

    public function enterNode(Node $node): ?int
    {
        // Callable creation is not dispatch. getArgs() asserts on placeholders.
        if ($node instanceof Expr\CallLike && $node->isPartialFunctionApplication()) {
            return null;
        }
        if ($node instanceof Stmt\Namespace_) {
            $this->namespace = $node->name !== null ? $node->name->toString() : null;
            $this->useMap = [];
            $this->primeFlowFunctions($node->stmts);
            return null;
        }

        if ($node instanceof Stmt\Use_ || $node instanceof Stmt\GroupUse) {
            $prefix = $node instanceof Stmt\GroupUse ? $node->prefix->toString() . '\\' : '';
            foreach ($node->uses as $use) {
                if (!$this->canRecord()) {
                    return NodeTraverser::STOP_TRAVERSAL;
                }
                $kind = $this->importKind($node, $use);
                $fqn = $prefix . $use->name->toString();
                $alias = $use->getAlias()->toString();
                if ($kind === 'normal') {
                    $this->useMap[strtolower($alias)] = $fqn;
                }
                $this->useImports[] = [
                    'fqn' => $fqn,
                    'alias' => $alias,
                    'kind' => $kind,
                    'namespace' => $this->namespace,
                    'line_start' => max(1, $use->getStartLine()),
                    'line_end' => max(1, $use->getEndLine()),
                ];
            }
            return null;
        }

        if ($node instanceof Stmt\Const_) {
            foreach ($node->consts as $const) {
                if (count($this->constants) >= 128) {
                    break;
                }
                $cName = $const->name->toString();
                if (!isSensitiveKeyName($cName)) {
                    $res = $this->resolveStringExpr($const->value);
                    if ($res['val'] !== null && !$res['is_dynamic']) {
                        $this->constants[$cName] = $res['val'];
                    }
                }
            }
            return null;
        }

        if ($node instanceof Expr\Assign && $node->var instanceof Expr\Variable && is_string($node->var->name)) {
            $vName = $node->var->name;
            if (!isSensitiveKeyName($vName)) {
                $res = $this->resolveStringExpr($node->expr);
                if ($res['val'] !== null && !$res['is_dynamic'] && count($this->localStrings) < 64) {
                    $this->localStrings[$vName] = $res['val'];
                } else {
                    unset($this->localStrings[$vName]);
                }
            }
            return null;
        }

        if ($node instanceof Stmt\ClassLike) {
            $shortName = $node->name !== null ? $node->name->toString() : 'AnonymousClass@line' . max(1, $node->getStartLine());
            $fqn = $this->namespace !== null && $this->namespace !== '' ? $this->namespace . '\\' . $shortName : $shortName;
            $kind = 'class';
            $extends = null;
            $implements = [];
            $isAbstract = false;
            $isReadonly = false;
            if ($node instanceof Stmt\Interface_) {
                $kind = 'interface';
                $extends = $node->extends !== [] ? implode(', ', array_map(fn (Name $n): string => $this->resolveClassRef($n->toString()), $node->extends)) : null;
            } elseif ($node instanceof Stmt\Trait_) {
                $kind = 'trait';
            } elseif ($node instanceof Stmt\Class_) {
                $extends = $node->extends !== null ? $this->resolveClassRef($node->extends->toString()) : null;
                $implements = array_map(fn (Name $n): string => $this->resolveClassRef($n->toString()), $node->implements);
                $isAbstract = $node->isAbstract();
                $isReadonly = $node->isReadonly();
            }

            if ($node instanceof Stmt\Enum_) {
                $kind = 'enum';
                $implements = array_map(fn (Name $n): string => $this->resolveClassRef($n->toString()), $node->implements);
            }
            $constantSymbols = [];
            $traitsUsed = [];
            $properties = [];
            $propertyClasses = [];
            foreach ($node->stmts as $stmt) {
                if ($stmt instanceof Stmt\ClassConst || $stmt instanceof Stmt\EnumCase) {
                    foreach ($stmt instanceof Stmt\EnumCase ? [$stmt] : $stmt->consts as $c) {
                        if (!$this->canRecord()) {
                            return NodeTraverser::STOP_TRAVERSAL;
                        }
                        $constantSymbols[] = ['name' => $c->name->toString(),
                            'line_start' => $c->getStartLine(), 'line_end' => $c->getEndLine()];
                    }
                }
                if ($stmt instanceof Stmt\TraitUse) {
                    foreach ($stmt->traits as $tr) {
                        $traitsUsed[] = $this->resolveClassRef($tr->toString());
                    }
                } elseif ($stmt instanceof Stmt\ClassConst) {
                    foreach ($stmt->consts as $const) {
                        if (count($this->constants) >= 128) {
                            break;
                        }
                        $cName = $const->name->toString();
                        if (!isSensitiveKeyName($cName)) {
                            $res = $this->resolveStringExpr($const->value);
                            if ($res['val'] !== null && !$res['is_dynamic']) {
                                $this->constants[$fqn . '::' . $cName] = $res['val'];
                                $this->constants['self::' . $cName] = $res['val'];
                            }
                        }
                    }
                } elseif ($stmt instanceof Stmt\Property) {
                    $vis = extractVisibility($stmt->flags);
                    $typeHint = formatNameNode($stmt->type);
                    if ($typeHint === null) {
                        $docTypes = extractDocblockTypes($stmt->getDocComment());
                        $typeHint = is_object($docTypes) ? ($docTypes->{'@var'} ?? null) : null;
                    }
                    if ($typeHint !== null && !in_array($typeHint, ['string', 'int', 'float', 'bool', 'array', 'mixed', 'callable'], true)) {
                        $typeHint = $this->resolveClassRef($typeHint);
                    }
                    $propAttrs = $this->extractAttributes($stmt->attrGroups);
                    foreach ($stmt->props as $prop) {
                        $pName = $prop->name->toString();
                        if (!$stmt->isStatic() && $stmt->type instanceof Name) {
                            $propertyClasses[$pName] = $this->resolveFlowClass($stmt->type);
                        }
                        $defaultStr = null;
                        $defaultList = [];
                        if (!isSensitiveKeyName($pName) && strtolower($pName) !== 'hidden' && $prop->default !== null) {
                            if ($prop->default instanceof Expr\Array_) {
                                $arrDef = $this->extractArrayData($prop->default);
                                $defaultList = $arrDef['items'] !== []
                                    ? array_slice($arrDef['items'], 0, 24)
                                    : array_slice($arrDef['keys'], 0, 24);
                            } else {
                                $defRes = $this->resolveStringExpr($prop->default);
                                if ($defRes['val'] !== null && !$defRes['is_dynamic']) {
                                    $defaultStr = redactSnippet($defRes['val']);
                                }
                            }
                        }
                        $properties[] = [
                            'name' => $pName,
                            'visibility' => $vis,
                            'type_hint' => $typeHint,
                            'is_static' => ($stmt->flags & Stmt\Class_::MODIFIER_STATIC) !== 0,
                            'is_readonly' => ($stmt->flags & Stmt\Class_::MODIFIER_READONLY) !== 0,
                            'attributes' => $propAttrs,
                            'default_str' => $defaultStr,
                            'default_list' => $defaultList,
                            'line_start' => max(1, $prop->getStartLine()),
                            'line_end' => max(1, $prop->getEndLine()),
                        ];
                    }
                } elseif ($stmt instanceof Stmt\ClassMethod
                    && strtolower($stmt->name->toString()) === '__construct') {
                    foreach ($stmt->params as $param) {
                        if ($param->flags !== 0 && $param->type instanceof Name
                            && $param->var instanceof Expr\Variable && is_string($param->var->name)) {
                            $propertyClasses[$param->var->name] = $this->resolveFlowClass($param->type);
                        }
                    }
                }
            }

            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }

            $idx = count($this->declarations);
            $this->declarations[] = [
                'kind' => $kind,
                'name' => $shortName,
                'fqn' => $fqn,
                'extends' => $extends,
                'implements' => $implements,
                'resolved_contracts' => $node instanceof Stmt\Class_
                    ? array_values(array_filter(array_map($this->resolveFlowClass(...),$node->implements))) : [],
                'traits_used' => $traitsUsed,
                'constants' => $constantSymbols,
                'is_abstract' => $isAbstract,
                'is_final' => $node instanceof Stmt\Class_ && $node->isFinal(),
                'is_readonly' => $isReadonly,
                'attributes' => $this->extractAttributes($node->attrGroups),
                'properties' => $properties,
                'receiver_facts' => ($facts16=(new ReceiverFacts())->inspect($node)) ? $facts16 + [
                    'interfaces' => $node instanceof Stmt\Class_ ? array_filter(array_map($this->resolveFlowClass(...),$node->implements)) : [],
                    'parent' => $node instanceof Stmt\Class_ && $node->extends ? $this->resolveFlowClass($node->extends) : null,
                    'traits' => array_merge(...array_map(fn($use)=>array_map($this->resolveFlowClass(...),$use->traits),$node->getTraitUses())),
                ] : null,
                'methods' => [],
                'line_start' => max(1, $node->getStartLine()),
                'line_end' => max(1, $node->getEndLine()),
            ];
            $this->propertyClassesByDeclaration[$idx] = array_filter($propertyClasses);
            if ($node instanceof Stmt\Class_ && $node->name) {
                (new LaravelTransport($this->resolveFlowClass(...), $this->isFlowFunction(...)))
                    ->inspect($node, $this->propertyClassesByDeclaration[$idx]);
            }
            if ($node instanceof Stmt\Class_ && $node->name && count($this->transactions)<256) {
                $callbacks = new TransactionCallbacks($this->resolveFlowClass(...), $fqn);
                foreach ($callbacks->analyse($node) as $edge) {
                    if (!$this->canRecord()) return NodeTraverser::STOP_TRAVERSAL;
                    $this->transactions[] = $edge;
                }
            }
            foreach ($node->getMethods() as $method) {
                if ($method->isPrivate() && !$method->isStatic() && $method->stmts
                    && $method->returnType instanceof Node\Identifier
                    && strtolower($method->returnType->toString()) === 'void'
                    && !array_filter($method->params, fn ($p) => $p->byRef || $p->variadic)) {
                    $this->localObservers[$idx][strtolower($method->name->toString())] = count($method->params);
                }
            }
            if ($node instanceof Stmt\Class_ && $node->name && !$this->callbackLimit) {
                $facts = new CallableFacts($this->resolveFlowClass(...), $this->isFlowFunction(...), $fqn);
                foreach ($facts->analyse($node) as $fact) {
                    if (count($this->callables) >= 128) {
                        $this->callbackLimit = true;
                        break;
                    }
                    if (!$this->canRecord()) return NodeTraverser::STOP_TRAVERSAL;
                    $this->callables[] = $fact;
                }
                $this->callbackLimit = $this->callbackLimit || $facts->limited;
            }
            $this->declStack[] = $idx;
            $this->symbolStack[] = $fqn;
            return null;
        }

        if ($node instanceof Stmt\ClassMethod) {
            $this->localStrings = [];
            $methodName = $node->name->toString();
            $clsFqn = $this->currentSymbol() ?? 'AnonymousClass';
            $symbolName = $clsFqn . '::' . $methodName;
            $stmts = $node->stmts;
            $bodyCount = is_array($stmts) ? count($stmts) : 0;
            $doc = $node->getDocComment();
            $docTypes = extractDocblockTypes($doc);
            $params = extractParams($node->params);
            foreach ($params as $pos => &$p) {
                $param = $node->params[$pos];
                if ($param->type instanceof Name) {
                    $p['type_hint'] = $this->resolveFlowClass($param->type);
                    if (!$param->byRef && !$param->variadic && $param->default === null && $stmts) {
                        // A prior use (including by-reference passing) invalidates this proof.
                        foreach ($stmts as $statement) {
                            $call = ($statement instanceof Stmt\Expression || $statement instanceof Stmt\Return_)
                                ? $statement->expr : null;
                            if ($call instanceof Expr\Assign && $call->var instanceof Expr\Variable) {
                                $call = $call->expr;
                            }
                            if ($call instanceof Expr\MethodCall && $call->var instanceof Expr\Variable
                                && $call->var->name === $p['name']) {
                                $call->setAttribute('first_receiver', $p['type_hint']);
                                break;
                            }
                            if (!($statement instanceof Stmt\Expression)
                                || (new \PhpParser\NodeFinder())->findFirst([$statement],
                                    fn(Node $n): bool => ($n instanceof Expr\Variable
                                        && (!is_string($n->name) || $n->name === $p['name']))
                                        || $n instanceof Expr\FuncCall || $n instanceof Expr\Eval_)) {
                                break;
                            }
                        }
                    }
                } elseif ($p['type_hint'] !== null && !in_array($p['type_hint'], ['string', 'int', 'float', 'bool', 'array', 'mixed', 'callable'], true)) {
                    $p['type_hint'] = $this->resolveClassRef($p['type_hint']);
                }
            }
            unset($p);
            $this->markRequestFlow($node, $params);
            $this->startOutboundFlow($stmts ?? [], $node->params, $node->isStatic() ? null : $clsFqn);
            $methodRecord = [
                'name' => $methodName,
                'visibility' => extractVisibility($node->flags),
                'is_static' => $node->isStatic(),
                'params' => $params,
                'selector' => $node->getAttribute('selector') && $node->returnType instanceof Name
                    && ($contract=$this->resolveFlowClass($node->returnType))
                    ? $node->getAttribute('selector') + ['contract'=>$contract] : null,
                'return_type' => formatNameNode($node->returnType),
                'attributes' => $this->extractAttributes($node->attrGroups),
                'docblock_tags' => extractDocblockTags($doc),
                'docblock_types' => $docTypes,
                'body_stmt_count' => $bodyCount,
                'has_non_trivial_body' => hasNonTrivialMethodBody($stmts),
                'line_start' => max(1, $node->getStartLine()),
                'line_end' => max(1, $node->getEndLine()),
            ];
            if ($this->declStack !== []) {
                $declIdx = end($this->declStack);
                $this->declarations[$declIdx]['methods'][] = $methodRecord;
            }
            $this->symbolStack[] = $symbolName;
            return null;
        }

        if ($node instanceof Stmt\Function_) {
            $this->localStrings = [];
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $shortName = $node->name->toString();
            $fqn = $this->namespace !== null && $this->namespace !== '' ? $this->namespace . '\\' . $shortName : $shortName;
            $doc = $node->getDocComment();
            $this->functions[] = [
                'name' => $shortName,
                'fqn' => $fqn,
                'params' => extractParams($node->params),
                'return_type' => formatNameNode($node->returnType),
                'attributes' => $this->extractAttributes($node->attrGroups),
                'docblock_tags' => extractDocblockTags($doc),
                'docblock_types' => extractDocblockTypes($doc),
                'body_stmt_count' => count($node->stmts),
                'has_non_trivial_body' => hasNonTrivialMethodBody($node->stmts),
                'line_start' => max(1, $node->getStartLine()),
                'line_end' => max(1, $node->getEndLine()),
            ];
            $this->symbolStack[] = $fqn . '()';
            $this->startOutboundFlow($node->stmts, $node->params);
            return null;
        }

        if ($node instanceof Expr\Closure || $node instanceof Expr\ArrowFunction) {
            $this->startOutboundFlow(
                $node instanceof Expr\Closure ? $node->stmts : [new Stmt\Return_($node->expr)], $node->params
            );
            $parent = $this->currentSymbol() ?? 'top';
            $this->symbolStack[] = $node->getAttribute('transaction_symbol')
                ?? '{closure}@' . $parent . ':' . max(1, $node->getStartLine());
            $cId = spl_object_id($node);
            if (isset($this->pendingGroupClosureVar[$cId]) && count($this->routeGroupVarStack) < 8) {
                $gVar = $this->pendingGroupClosureVar[$cId];
                unset($this->pendingGroupClosureVar[$cId]);
                $this->routeGroupVarStack[] = $gVar;
                $this->pushedGroupVarByNode[$cId] = $gVar;
            }
            return null;
        }

        if ($node instanceof Expr\MethodCall) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $isDynamicTarget = !($node->name instanceof Node\Identifier);
            $methodName = $node->name instanceof Node\Identifier ? $node->name->toString() : '{dynamic}';
            $objExpr = formatExprSummary($node->var);
            $callArgs = $node->getArgs();
            $summary = $this->summarizeCallArgs($callArgs, $methodName);
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());

            $mLow = strtolower($methodName);
            $callNodeId = spl_object_id($node);
            $postAttachedMw = $this->pendingCallMiddleware[$callNodeId] ?? [];
            unset($this->pendingCallMiddleware[$callNodeId]);

            // Handle post-route/post-group `->middleware(...)`, `->name(...)`, `->where(...)` chains
            if (in_array($mLow, ['middleware', 'name', 'where'], true)) {
                $curMws = $postAttachedMw;
                if ($mLow === 'middleware') {
                    foreach ($this->extractMiddlewareListFromArgs($callArgs) as $mwItem) {
                        if (!in_array($mwItem, $curMws, true)) {
                            $curMws[] = $mwItem;
                        }
                    }
                }
                if ($curMws !== [] && ($node->var instanceof Expr\MethodCall || $node->var instanceof Expr\StaticCall)) {
                    $targetId = spl_object_id($node->var);
                    $existing = $this->pendingCallMiddleware[$targetId] ?? [];
                    $this->pendingCallMiddleware[$targetId] = array_values(array_unique(array_merge($existing, $curMws)));
                }
            }

            // Collect pre-chained `->prefix(...)`, `->middleware(...)`, and `->controller(...)` across MethodCall / trailing StaticCall
            $preChainPrefix = null;
            $preChainController = null;
            $preChainMws = [];
            $curRecv = $node->var;
            $recvHops = 0;
            while (($curRecv instanceof Expr\MethodCall || $curRecv instanceof Expr\StaticCall) && $recvHops < 6) {
                $rmName = $curRecv->name instanceof Node\Identifier ? strtolower($curRecv->name->toString()) : '';
                if ($rmName === 'prefix' && $preChainPrefix === null) {
                    $pSum = $this->summarizeCallArgs(($curRecv->isPartialFunctionApplication() ? [] : $curRecv->getArgs()), 'prefix');
                    if (is_string($pSum['first_str_arg']) && str_starts_with($pSum['first_str_arg'], '/')) {
                        $preChainPrefix = $pSum['first_str_arg'];
                    }
                } elseif ($rmName === 'middleware') {
                    foreach ($this->extractMiddlewareListFromArgs(($curRecv->isPartialFunctionApplication() ? [] : $curRecv->getArgs())) as $mwItem) {
                        if (!in_array($mwItem, $preChainMws, true)) {
                            $preChainMws[] = $mwItem;
                        }
                    }
                } elseif ($rmName === 'controller' && $preChainController === null) {
                    $cSum = $this->summarizeCallArgs(($curRecv->isPartialFunctionApplication() ? [] : $curRecv->getArgs()), 'controller');
                    if (is_string($cSum['first_str_arg']) && $cSum['first_str_arg'] !== '') {
                        $preChainController = $cSum['first_str_arg'];
                    }
                }
                if ($curRecv instanceof Expr\MethodCall) {
                    $curRecv = $curRecv->var;
                } else {
                    break;
                }
                $recvHops++;
            }

            // Track lexical group prefix, controller & middleware ($router->group('/api/v1', fn) or Route::prefix('/v1')->group(fn))
            if ($mLow === 'group') {
                $groupArrayMws = $this->inspectGroupArgs($callArgs);
                if (count($this->routePrefixStack) < 8) {
                    $prefixCandidate = null;
                    $kvObj = $summary['array_kv'];
                    $kvPrefix = is_object($kvObj) ? ($kvObj->prefix ?? null) : null;
                    if (is_string($summary['first_str_arg']) && str_starts_with($summary['first_str_arg'], '/')) {
                        $prefixCandidate = $summary['first_str_arg'];
                    } elseif (is_string($kvPrefix) && str_starts_with($kvPrefix, '/')) {
                        $prefixCandidate = $kvPrefix;
                    } elseif ($preChainPrefix !== null) {
                        $prefixCandidate = $preChainPrefix;
                    }
                    if ($prefixCandidate !== null) {
                        $this->routePrefixStack[] = $prefixCandidate;
                        $this->pushedPrefixByNode[$callNodeId] = $prefixCandidate;
                    }
                }
                $combinedGroupMws = array_values(array_unique(array_merge($preChainMws, $groupArrayMws, $postAttachedMw)));
                if ($combinedGroupMws !== [] && count($this->routeMiddlewareStack) < 8) {
                    $this->routeMiddlewareStack[] = $combinedGroupMws;
                    $this->pushedMiddlewareByNode[$callNodeId] = $combinedGroupMws;
                }
                if ($preChainController !== null && count($this->routeControllerStack) < 8) {
                    $this->routeControllerStack[] = $preChainController;
                    $this->pushedControllerByNode[$callNodeId] = $preChainController;
                }
            }

            $effectiveMiddlewares = array_values(
                array_unique(array_merge($this->currentRouteMiddlewares(), $preChainMws, $postAttachedMw))
            );
            $effectiveController = $preChainController ?? ($this->routeControllerStack !== [] ? end($this->routeControllerStack) : null);
            $isGroupRouterVar = $this->isActiveGroupRouterReceiver($node->var);

            $firstValue = ($node->args[0] ?? null) instanceof Node\Arg ? $node->args[0]->value : null;
            $this->methodCalls[] = array_merge([
                'transport_proof' => $node->getAttribute('transport_proof'),
                'app_receiver' => $node->getAttribute('app_receiver'),
                'registration' => $node->getAttribute('registration'),
                'registration_builder' => ($builder=$node->getAttribute('registration_builder'))
                    ? $this->resolveFlowClass($builder) : null,
                'selector_method' => $node->var instanceof Expr\MethodCall && !$node->var->args
                    && $node->var->name instanceof Node\Identifier && $node->var->var instanceof Expr\PropertyFetch
                    && $node->var->var->var instanceof Expr\Variable && $node->var->var->var->name==='this'
                    ? $node->var->name->name : null,
                'handler_class' => $methodName==='handler' && $firstValue instanceof Expr\ClassConstFetch
                    && $firstValue->class instanceof Name && $firstValue->name instanceof Node\Identifier
                    && $firstValue->name->name==='class' ? $this->resolveFlowClass($firstValue->class) : null,
                ...$this->outboundFacts($node),
                'source_offset' => $node->getEndFilePos(),
                'dispatch_path' => $node->getAttribute('dispatch_path', 'unresolved'),
                'upstream_status_check' => $node->getAttribute('upstream_status_check'),
                'forwarded' => $node->getAttribute('forwarded'),
                'local_receiver_class' => $node->getAttribute('local_receiver_class'),
                'local_receiver_is_this' => $node->getAttribute('local_receiver_is_this', false),
                'receiver_root_class' => $node->getAttribute('receiver_root_class')
                    ?? $this->receiverRootClass($node->var),
                'first_receiver' => $node->getAttribute('first_receiver'),
                'direct_receiver' => ($node->var instanceof Expr\PropertyFetch || $node->var instanceof Expr\New_)
                    ? $this->receiverRootClass($node->var) : null,
                'argument_names' => array_map(static fn ($arg) => $arg instanceof Node\Arg
                    && $arg->name === null && !$arg->unpack && $arg->value instanceof Expr\Variable
                    && is_string($arg->value->name) ? $arg->value->name : null, array_slice($callArgs, 0, 16)),
                'object_expr' => $objExpr,
                'method_name' => $methodName,
                'is_dynamic_target' => $isDynamicTarget,
                'literal_route_path' => $this->literalRoutePath($callArgs, $methodName),
                'route_prefix' => $this->currentRoutePrefix(),
                'route_middleware' => array_slice($effectiveMiddlewares, 0, 12),
                'route_controller' => $effectiveController,
                'is_group_router_var' => $isGroupRouterVar,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ], $summary);
            return null;
        }

        if ($node instanceof Expr\StaticCall) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $isDynamicTarget = !($node->class instanceof Name) || !($node->name instanceof Node\Identifier);
            $rawClass = formatNameNode($node->class) ?? '{dynamic}';
            $className = $rawClass !== '{dynamic}' ? $this->resolveClassRef($rawClass) : '{dynamic}';
            $methodName = $node->name instanceof Node\Identifier ? $node->name->toString() : '{dynamic}';
            $callArgs = $node->getArgs();
            $summary = $this->summarizeCallArgs($callArgs, $className . '::' . $methodName);
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());

            $callNodeId = spl_object_id($node);
            $postAttachedMw = $this->pendingCallMiddleware[$callNodeId] ?? [];
            unset($this->pendingCallMiddleware[$callNodeId]);

            if (strtolower($methodName) === 'group') {
                $groupArrayMws = $this->inspectGroupArgs($callArgs);
                if (count($this->routePrefixStack) < 8) {
                    $prefixCandidate = null;
                    $kvObj = $summary['array_kv'];
                    $kvPrefix = is_object($kvObj) ? ($kvObj->prefix ?? null) : null;
                    if (is_string($summary['first_str_arg']) && str_starts_with($summary['first_str_arg'], '/')) {
                        $prefixCandidate = $summary['first_str_arg'];
                    } elseif (is_string($kvPrefix) && str_starts_with($kvPrefix, '/')) {
                        $prefixCandidate = $kvPrefix;
                    }
                    if ($prefixCandidate !== null) {
                        $this->routePrefixStack[] = $prefixCandidate;
                        $this->pushedPrefixByNode[$callNodeId] = $prefixCandidate;
                    }
                }
                $combinedGroupMws = array_values(array_unique(array_merge($groupArrayMws, $postAttachedMw)));
                if ($combinedGroupMws !== [] && count($this->routeMiddlewareStack) < 8) {
                    $this->routeMiddlewareStack[] = $combinedGroupMws;
                    $this->pushedMiddlewareByNode[$callNodeId] = $combinedGroupMws;
                }
            }

            $effectiveMiddlewares = array_values(
                array_unique(array_merge($this->currentRouteMiddlewares(), $postAttachedMw))
            );

            $this->staticCalls[] = array_merge([
                'mock_responses' => $methodName==='fake' ? ReceiverFacts::mocks($node) : [],
                ...$this->outboundFacts($node),
                'source_offset' => $node->getEndFilePos(),
                'dispatch_path' => $node->getAttribute('dispatch_path', 'unresolved'),
                'class_name' => $className,
                'method_name' => $methodName,
                'is_dynamic_target' => $isDynamicTarget,
                'literal_route_path' => $this->literalRoutePath($callArgs, $methodName),
                'route_prefix' => $this->currentRoutePrefix(),
                'route_middleware' => array_slice($effectiveMiddlewares, 0, 12),
                'route_controller' => $this->routeControllerStack !== [] ? end($this->routeControllerStack) : null,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ], $summary);
            return null;
        }

        if ($node instanceof Expr\FuncCall) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $isDynamicTarget = !($node->name instanceof Name);
            $fnName = formatNameNode($node->name) ?? '{dynamic}';
            $fnLow = strtolower($fnName);
            $args = $node->getArgs();
            $redactFromIdx = null;
            if ($fnLow === 'define' && isset($args[0]) && $args[0] instanceof Node\Arg && $args[0]->value instanceof Scalar\String_) {
                if (isSensitiveKeyName($args[0]->value->value)) {
                    $redactFromIdx = 1;
                }
            } elseif (in_array($fnLow, ['hash_hmac', 'mysqli_connect'], true)) {
                $redactFromIdx = 2;
            } elseif ($fnLow === 'curl_setopt' && isset($args[1]) && $args[1] instanceof Node\Arg) {
                $opt = formatExprSummary($args[1]->value);
                if (preg_match('/CURLOPT_(?:USERPWD|XOAUTH2_BEARER)/i', $opt)) {
                    $redactFromIdx = 2;
                }
            }
            $summary = $this->summarizeCallArgs($args, $fnName, $redactFromIdx);
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->functionCalls[] = array_merge([
                'function_name' => $fnName,
                'source_offset' => $node->getEndFilePos(),
                'returned_config_path' => $node->getAttribute('returned_config_path'),
                'is_dynamic_target' => $isDynamicTarget,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ], $summary);
            return null;
        }

        if ($node instanceof Expr\Isset_ || $node instanceof Expr\Empty_) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $fnName = $node instanceof Expr\Isset_ ? 'isset' : 'empty';
            $allSummaries = [];
            if ($node instanceof Expr\Isset_) {
                foreach ($node->vars as $v) {
                    $allSummaries[] = formatExprSummary($v);
                }
            } else {
                $allSummaries[] = formatExprSummary($node->expr);
            }
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->functionCalls[] = [
                'function_name' => $fnName,
                'arg_count' => count($allSummaries),
                'first_str_arg' => $allSummaries[0] ?? null,
                'second_str_arg' => $allSummaries[1] ?? null,
                'all_str_args' => $allSummaries,
                'array_keys' => [],
                'array_kv' => (object) [],
                'has_dynamic_arg' => false,
                'resolved_from_local' => false,
                'is_dynamic_target' => false,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ];
            return null;
        }

        if ($node instanceof Expr\Exit_ || $node instanceof Expr\Include_ || $node instanceof Expr\Eval_) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $fnName = $node instanceof Expr\Exit_ ? 'exit' : ($node instanceof Expr\Eval_ ? 'eval' : 'include');
            $targetExpr = $node->expr ?? null;
            $resolved = $targetExpr !== null ? $this->resolveStringExpr($targetExpr) : ['val' => null, 'from_local' => false, 'is_dynamic' => false];
            // A fixed __DIR__ suffix has a static spelling. Do not load the file or
            // claim it exists. Any variable path component remains unresolved.
            if ($node instanceof Expr\Include_ && $targetExpr instanceof Expr\BinaryOp\Concat
                && $targetExpr->left instanceof Scalar\MagicConst\Dir
                && $targetExpr->right instanceof Scalar\String_
                && preg_match('~^/[a-zA-Z0-9_./-]{1,240}\.php$~D', $targetExpr->right->value)) {
                $resolved = ['val' => '__DIR__' . $targetExpr->right->value,
                    'from_local' => false, 'is_dynamic' => false];
            }
            $firstArg = $resolved['val'];
            if ($firstArg === null && $targetExpr instanceof Scalar\Int_) {
                $firstArg = (string) $targetExpr->value;
            }
            $isDyn = $node instanceof Expr\Eval_ || ($node instanceof Expr\Include_ && ($resolved['is_dynamic'] || $resolved['val'] === null));
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->functionCalls[] = [
                'function_name' => $fnName,
                'arg_count' => $targetExpr !== null ? 1 : 0,
                'first_str_arg' => $firstArg,
                'second_str_arg' => null,
                'all_str_args' => $firstArg !== null ? [$firstArg] : [],
                'array_keys' => [],
                'array_kv' => (object) [],
                'has_dynamic_arg' => $isDyn,
                'resolved_from_local' => $resolved['from_local'],
                'is_dynamic_target' => $isDyn,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ];
            return null;
        }

        if ($node instanceof Expr\New_) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $isDynamicTarget = !($node->class instanceof Name) && !($node->class instanceof Stmt\Class_);
            $rawCls = formatNameNode($node->class) ?? ($node->class instanceof Stmt\Class_ ? 'AnonymousClass' : '{dynamic}');
            $clsName = ($rawCls !== '{dynamic}' && $rawCls !== 'AnonymousClass') ? $this->resolveClassRef($rawCls) : $rawCls;
            $redactFromIdx = in_array(strtolower(ltrim($clsName, '\\')), ['pdo', 'mysqli'], true) ? 2 : null;
            $summary = $this->summarizeCallArgs($node->getArgs(), $clsName, $redactFromIdx);
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->instantiations[] = array_merge([
                'class_name' => $clsName,
                'is_dynamic_target' => $isDynamicTarget,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ], $summary);
            return null;
        }

        if ($node instanceof Expr\ArrayDimFetch && $node->var instanceof Expr\Variable && is_string($node->var->name)) {
            $sgName = '$' . $node->var->name;
            if (in_array($sgName, ['$_SERVER', '$_GET', '$_POST', '$_ENV', '$_REQUEST', '$_COOKIE', '$_SESSION'], true)) {
                if (!$this->canRecord()) {
                    return NodeTraverser::STOP_TRAVERSAL;
                }
                $key = $node->dim instanceof Scalar\String_ ? $node->dim->value : null;
                $lineStart = max(1, $node->getStartLine());
                $lineEnd = max(1, $node->getEndLine());
                $this->superglobalAccesses[] = [
                    'superglobal' => $sgName,
                    'key' => $key,
                    'is_dynamic_key' => $key === null,
                    'symbol_name' => $this->currentSymbol(),
                    'line_start' => $lineStart,
                    'line_end' => $lineEnd,
                    'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
                ];
            }
            return null;
        }

        if ($node instanceof Stmt\Switch_) {
            $condSummary = formatExprSummary($node->cond);
            foreach ($node->cases as $caseNode) {
                if ($caseNode->cond === null) {
                    continue;
                }
                $res = $this->resolveStringExpr($caseNode->cond);
                $lit = $res['val'];
                if ($lit !== null && (str_starts_with($lit, '/') || in_array(strtoupper($lit), ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'], true))) {
                    if (!$this->canRecord()) {
                        return NodeTraverser::STOP_TRAVERSAL;
                    }
                    $lineStart = max(1, $caseNode->getStartLine());
                    $lineEnd = max(1, $caseNode->getEndLine());
                    $this->routeBranches[] = [
                        'switch_expr' => $condSummary,
                        'case_value' => $lit,
                        'symbol_name' => $this->currentSymbol(),
                        'line_start' => $lineStart,
                        'line_end' => $lineEnd,
                        'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
                    ];
                }
            }
            return null;
        }

        if ($node instanceof Expr\Match_) {
            $condSummary = formatExprSummary($node->cond);
            foreach ($node->arms as $arm) {
                if ($arm->conds === null) {
                    continue;
                }
                foreach ($arm->conds as $condExpr) {
                    $res = $this->resolveStringExpr($condExpr);
                    $lit = $res['val'];
                    if ($lit !== null && (str_starts_with($lit, '/') || in_array(strtoupper($lit), ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'], true))) {
                        if (!$this->canRecord()) {
                            return NodeTraverser::STOP_TRAVERSAL;
                        }
                        $lineStart = max(1, $arm->getStartLine());
                        $lineEnd = max(1, $arm->getEndLine());
                        $this->routeBranches[] = [
                            'switch_expr' => $condSummary,
                            'case_value' => $lit,
                            'symbol_name' => $this->currentSymbol(),
                            'line_start' => $lineStart,
                            'line_end' => $lineEnd,
                            'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
                        ];
                    }
                }
            }
            return null;
        }

        if ($node instanceof Expr\BinaryOp\Identical || $node instanceof Expr\BinaryOp\Equal) {
            $leftRes = $this->resolveStringExpr($node->left);
            $rightRes = $this->resolveStringExpr($node->right);
            $lit = $leftRes['val'] ?? $rightRes['val'];
            $other = $leftRes['val'] !== null ? $node->right : $node->left;
            if ($lit !== null && (str_starts_with($lit, '/') || in_array(strtoupper($lit), ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'], true))) {
                $otherStr = strtolower(formatExprSummary($other));
                if (str_contains($otherStr, 'uri') || str_contains($otherStr, 'path') || str_contains($otherStr, 'method') || str_contains($otherStr, 'route') || str_contains($otherStr, '$_server')) {
                    if (!$this->canRecord()) {
                        return NodeTraverser::STOP_TRAVERSAL;
                    }
                    $lineStart = max(1, $node->getStartLine());
                    $lineEnd = max(1, $node->getEndLine());
                    $this->routeBranches[] = [
                        'switch_expr' => formatExprSummary($other),
                        'case_value' => $lit,
                        'symbol_name' => $this->currentSymbol(),
                        'line_start' => $lineStart,
                        'line_end' => $lineEnd,
                        'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
                    ];
                }
            }
            return null;
        }

        if ($node instanceof Stmt\Return_) {
            $isArr = $node->expr instanceof Expr\Array_;
            $symKey = ($this->currentSymbol() ?? 'top') . '|' . ($isArr ? 'Array@' . max(1, $node->getStartLine()) : ($node->expr !== null ? $node->expr->getType() : 'void'));
            if (!isset($this->seenReturnSummary[$symKey])) {
                $this->seenReturnSummary[$symKey] = true;
                if (!$this->canRecord()) {
                    return NodeTraverser::STOP_TRAVERSAL;
                }
                $arrKeys = [];
                $arrKv = [];
                if ($node->expr instanceof Expr\Array_) {
                    $arrData = $this->extractArrayData($node->expr);
                    $arrKeys = array_slice($arrData['keys'], 0, 24);
                    $arrKv = $arrData['kv'];
                }
                $this->returnStatements[] = [
                    'has_value' => $node->expr !== null,
                    'expr_kind' => $node->expr !== null ? $node->expr->getType() : null,
                    'array_keys' => $arrKeys,
                    'array_kv' => (object) $arrKv,
                    'symbol_name' => $this->currentSymbol(),
                    'line_start' => max(1, $node->getStartLine()),
                    'line_end' => max(1, $node->getEndLine()),
                ];
            }
            return null;
        }

        if ($node instanceof Expr\Throw_) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $excCls = null;
            if ($node->expr instanceof Expr\New_) {
                $rawExc = formatNameNode($node->expr->class);
                $excCls = $rawExc !== null ? $this->resolveClassRef($rawExc) : null;
            }
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->throwStatements[] = [
                'exception_class' => $excCls,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ];
            return null;
        }

        if ($node instanceof Stmt\Catch_) {
            if (!$this->canRecord()) {
                return NodeTraverser::STOP_TRAVERSAL;
            }
            $types = array_map(fn (Name $n): string => $this->resolveClassRef($n->toString()), $node->types);
            $lineStart = max(1, $node->getStartLine());
            $lineEnd = max(1, $node->getEndLine());
            $this->catchBlocks[] = [
                'exception_types' => $types,
                'symbol_name' => $this->currentSymbol(),
                'line_start' => $lineStart,
                'line_end' => $lineEnd,
                'excerpt' => buildExcerpt($this->lines, $lineStart, $lineEnd),
            ];
            return null;
        }

        return null;
    }

    public function leaveNode(Node $node): null
    {
        $objId = spl_object_id($node);
        if (isset($this->pushedPrefixByNode[$objId])) {
            array_pop($this->routePrefixStack);
            unset($this->pushedPrefixByNode[$objId]);
        }
        if (isset($this->pushedMiddlewareByNode[$objId])) {
            array_pop($this->routeMiddlewareStack);
            unset($this->pushedMiddlewareByNode[$objId]);
        }
        if (isset($this->pushedGroupVarByNode[$objId])) {
            array_pop($this->routeGroupVarStack);
            unset($this->pushedGroupVarByNode[$objId]);
        }
        if (isset($this->pushedControllerByNode[$objId])) {
            array_pop($this->routeControllerStack);
            unset($this->pushedControllerByNode[$objId]);
        }

        if ($node instanceof Stmt\Namespace_ && $node->stmts !== null) {
            $this->namespace = null;
            $this->useMap = [];
        } elseif ($node instanceof Stmt\ClassLike) {
            if ($this->declStack !== []) {
                array_pop($this->declStack);
            }
            if ($this->symbolStack !== []) {
                array_pop($this->symbolStack);
            }
        } elseif ($node instanceof Stmt\ClassMethod || $node instanceof Stmt\Function_ || $node instanceof Expr\Closure || $node instanceof Expr\ArrowFunction) {
            array_pop($this->outboundFlowLimits);
            if ($this->symbolStack !== []) {
                array_pop($this->symbolStack);
            }
            $this->localStrings = [];
        }
        return null;
    }
}

function buildTargetParser(ParserFactory $factory, string $targetPhp): array
{
    $normalized = strtolower(trim($targetPhp));
    if ($normalized !== '' && $normalized !== 'newest' && preg_match('/^(\d+)\.(\d+)$/', $normalized, $m)) {
        $major = (int) $m[1];
        $minor = (int) $m[2];
        try {
            $phpVer = PhpVersion::fromComponents($major, $minor);
            return [$factory->createForVersion($phpVer), $major . '.' . $minor];
        } catch (Throwable) {
            // Unsupported version component falls back safely to newest supported
        }
    }
    return [$factory->createForNewestSupportedVersion(), 'newest'];
}

function parseIntArg(array $opts, string $name, int $default): int
{
    if (!isset($opts[$name]) || !is_string($opts[$name])) {
        return $default;
    }
    $val = (int) $opts[$name];
    return $val > 0 ? $val : $default;
}

/** Mark only literal config paths whose returned values are direct env() calls. */
function markReturnedConfigEnvCalls(Expr\Array_ $array, string $prefix = '', int $depth = 0): void
{
    if ($depth >= 8) {
        return;
    }
    $items = [];
    foreach ($array->items as $item) {
        if ($item === null || $item->unpack || !$item->key instanceof Scalar\String_
            || !preg_match('/^[A-Za-z0-9_-]+$/D', $item->key->value)
            || array_key_exists($item->key->value, $items)) {
            return;
        }
        $items[$item->key->value] = $item->value;
    }
    foreach ($items as $key => $value) {
        $path = $prefix . $key;
        if (isSensitiveKeyName($path)) {
            continue;
        }
        if ($value instanceof Expr\Array_) {
            markReturnedConfigEnvCalls($value, $path . '.', $depth + 1);
        } elseif ($value instanceof Expr\FuncCall && $value->name instanceof Name
            && strtolower($value->name->toString()) === 'env' && !$value->isFirstClassCallable()) {
            $args = $value->getArgs();
            if (count($args) === 2 && !$args[0]->unpack && !$args[1]->unpack
                && $args[0]->name === null && $args[1]->name === null
                && $args[0]->value instanceof Scalar\String_
                && $args[1]->value instanceof Scalar\String_
                && !isSensitiveKeyName($args[0]->value->value)) {
                $value->setAttribute('returned_config_path', $path);
            }
        }
    }
}

function main(): int
{
    $opts = getopt('', [
        'repo:',
        'target-php:',
        'max-files:',
        'batch-start:',
        'batch-size:',
        'max-file-bytes:',
        'max-records-per-file:',
        'max-records-total:',
        'max-output-bytes:',
    ]);
    if (!is_array($opts)) {
        $opts = [];
    }

    $repoDir = isset($opts['repo']) && is_string($opts['repo']) ? $opts['repo'] : '/repo';
    $targetPhp = isset($opts['target-php']) && is_string($opts['target-php']) ? $opts['target-php'] : 'newest';
    $maxFiles = parseIntArg($opts, 'max-files', DEFAULT_MAX_FILES);
    $maxFileBytes = parseIntArg($opts, 'max-file-bytes', DEFAULT_MAX_FILE_BYTES);
    $maxRecordsPerFile = parseIntArg($opts, 'max-records-per-file', DEFAULT_MAX_RECORDS_PER_FILE);
    $maxRecordsTotal = parseIntArg($opts, 'max-records-total', DEFAULT_MAX_RECORDS_TOTAL);
    $maxOutputBytes = parseIntArg($opts, 'max-output-bytes', DEFAULT_MAX_OUTPUT_BYTES);

    $realRepoRoot = realpath($repoDir);
    if ($realRepoRoot === false || !is_dir($realRepoRoot)) {
        fwrite(STDERR, "Repository mount directory does not exist.\n");
        return 2;
    }

    $phpFiles = [];
    $iterator = new RecursiveIteratorIterator(
        new RecursiveDirectoryIterator($realRepoRoot, FilesystemIterator::SKIP_DOTS)
    );
    $rootPrefix = rtrim(str_replace('\\', '/', $realRepoRoot), '/') . '/';

    foreach ($iterator as $fileInfo) {
        if (!$fileInfo instanceof SplFileInfo) {
            continue;
        }
        if ($fileInfo->isLink() || !$fileInfo->isFile()) {
            continue;
        }
        $ext = strtolower($fileInfo->getExtension());
        if (!in_array($ext, ['php', 'phtml', 'inc'], true)) {
            continue;
        }
        $fullPath = str_replace('\\', '/', $fileInfo->getPathname());
        if (!str_starts_with($fullPath, $rootPrefix)) {
            continue;
        }
        $relPath = substr($fullPath, strlen($rootPrefix));
        if ($relPath === '' || str_contains($relPath, "\0")) {
            continue;
        }
        $phpFiles[] = [$relPath, $fullPath, (int) $fileInfo->getSize()];
    }

    usort($phpFiles, static fn (array $a, array $b): int => strcmp($a[0], $b[0]));

    $truncated = false;
    $truncationReasons = [];
    if (isset($opts['batch-size'])) {
        $start = parseIntArg($opts, 'batch-start', 0);
        $size = min($maxFiles, parseIntArg($opts, 'batch-size', $maxFiles));
        $phpFiles = array_slice($phpFiles, $start, $size);
    }
    if (count($phpFiles) > $maxFiles) {
        $phpFiles = array_slice($phpFiles, 0, $maxFiles);
        $truncated = true;
        $truncationReasons[] = "PHP file count exceeded max_files ({$maxFiles}); scan truncated deterministically.";
    }

    $factory = new ParserFactory();
    [$primaryParser, $selectedTarget] = buildTargetParser($factory, $targetPhp);
    $newestParser = $factory->createForNewestSupportedVersion();

    $parsedFiles = [];
    $totalRecords = 0;

    foreach ($phpFiles as [$relPath, $fullPath, $fileSize]) {
        if ($fileSize > $maxFileBytes) {
            $parsedFiles[] = [
                'relative_path' => $relPath,
                'line_count' => 0,
                'parse_errors' => [[
                    'message' => "File size ({$fileSize} bytes) exceeds parser limit ({$maxFileBytes} bytes).",
                    'line_start' => 1,
                    'line_end' => 1,
                ]],
                'version_compatibility_mismatch' => false,
                'target_parse_error' => null,
                'namespace' => null,
                'use_imports' => [],
                'declarations' => [],
                'functions' => [],
                'method_calls' => [],
                'static_calls' => [],
                'function_calls' => [],
                'instantiations' => [],
                'superglobal_accesses' => [],
                'route_branches' => [],
                'return_statements' => [],
                'throw_statements' => [],
                'catch_blocks' => [],
            ];
            continue;
        }

        $code = @file_get_contents($fullPath);
        if ($code === false) {
            $parsedFiles[] = [
                'relative_path' => $relPath,
                'line_count' => 0,
                'parse_errors' => [[
                    'message' => 'Failed to read PHP source file inside container.',
                    'line_start' => 1,
                    'line_end' => 1,
                ]],
                'version_compatibility_mismatch' => false,
                'target_parse_error' => null,
                'namespace' => null,
                'use_imports' => [],
                'declarations' => [],
                'functions' => [],
                'method_calls' => [],
                'static_calls' => [],
                'function_calls' => [],
                'instantiations' => [],
                'superglobal_accesses' => [],
                'route_branches' => [],
                'return_statements' => [],
                'throw_statements' => [],
                'catch_blocks' => [],
            ];
            continue;
        }

        if (str_starts_with($code, "\xEF\xBB\xBF")) {
            $code = substr($code, 3);
        }

        $lines = preg_split("/\r\n|\n|\r/", $code);
        if (!is_array($lines)) {
            $lines = [];
        }
        $lineCount = max(1, count($lines));

        $errorHandler = new ErrorHandler\Collecting();
        $stmts = $primaryParser->parse($code, $errorHandler);
        $versionMismatch = false;
        $targetParseError = null;
        $parseErrors = [];

        if ($errorHandler->hasErrors()) {
            $errors = $errorHandler->getErrors();
            $firstErr = $errors[0] ?? null;
            if ($selectedTarget !== 'newest') {
                $newestHandler = new ErrorHandler\Collecting();
                $newestStmts = $newestParser->parse($code, $newestHandler);
                if (!$newestHandler->hasErrors() && $newestStmts !== null) {
                    $versionMismatch = true;
                    $targetParseError = $firstErr instanceof Error ? $firstErr->getMessage() : 'Syntax requires newer PHP version';
                    $stmts = $newestStmts;
                }
            }
            if (!$versionMismatch) {
                foreach (array_slice($errors, 0, 10) as $err) {
                    $attrs = $err->getAttributes();
                    $errLine = isset($attrs['startLine']) ? max(1, (int) $attrs['startLine']) : max(1, $err->getStartLine());
                    $parseErrors[] = [
                        'message' => $err->getRawMessage(),
                        'line_start' => $errLine,
                        'line_end' => $errLine,
                    ];
                }
            }
        }

        $remainingBudget = max(0, $maxRecordsTotal - $totalRecords);
        $collector = new FileAstCollector($lines, $maxRecordsPerFile, $remainingBudget);
        if (is_array($stmts) && $remainingBudget > 0) {
            if (preg_match('~(?:^|/)config/[A-Za-z0-9_-]+\.php$~D', $relPath)) {
                $statements = array_values(array_filter($stmts, static function (Node $stmt): bool {
                    return !$stmt instanceof Stmt\Declare_ && !$stmt instanceof Stmt\Nop;
                }));
                if (count($statements) === 1 && $statements[0] instanceof Stmt\Return_
                    && $statements[0]->expr instanceof Expr\Array_) {
                    markReturnedConfigEnvCalls($statements[0]->expr);
                }
            }
            $traverser = new NodeTraverser();
            $collector->primeFlowFunctions($stmts);
            $traverser->addVisitor($collector);
            $traverser->traverse($stmts);
        } elseif ($remainingBudget === 0) {
            $collector->truncated = true;
        }

        $totalRecords += $collector->recordCount;
        if ($collector->truncated) {
            $truncated = true;
            $truncationReasons[] = "AST record cap reached while parsing {$relPath}.";
        }

        $parsedFiles[] = [
            'relative_path' => $relPath,
            'line_count' => $lineCount,
            'parse_errors' => $parseErrors,
            'version_compatibility_mismatch' => $versionMismatch,
            'target_parse_error' => $targetParseError,
            'namespace' => $collector->namespace,
            'use_imports' => $collector->useImports,
            'declarations' => $collector->declarations,
            'functions' => $collector->functions,
            'method_calls' => $collector->methodCalls,
            'transactions' => $collector->transactions,
            'callback_sites' => $collector->callables,
            'callback_limit' => $collector->callbackLimit,
            'static_calls' => $collector->staticCalls,
            'function_calls' => $collector->functionCalls,
            'instantiations' => $collector->instantiations,
            'superglobal_accesses' => $collector->superglobalAccesses,
            'route_branches' => $collector->routeBranches,
            'return_statements' => $collector->returnStatements,
            'throw_statements' => $collector->throwStatements,
            'catch_blocks' => $collector->catchBlocks,
        ];

        if ($totalRecords >= $maxRecordsTotal) {
            $truncated = true;
            $truncationReasons[] = "Total AST record budget ({$maxRecordsTotal}) reached; remaining files skipped.";
            break;
        }
    }

    $output = [
        'ast_schema_version' => AST_SCHEMA_VERSION,
        'php_runtime_version' => PHP_VERSION,
        'nikic_version' => NIKIC_PINNED_VERSION,
        'target_php_version' => $selectedTarget,
        'scanned_files_count' => count($parsedFiles),
        'total_records_count' => $totalRecords,
        'truncated' => $truncated,
        'truncation_reasons' => array_values(array_unique($truncationReasons)),
        'files' => $parsedFiles,
    ];

    $encoded = json_encode($output, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    if ($encoded === false) {
        fwrite(STDERR, "Failed to encode AST parser JSON output.\n");
        return 3;
    }

    if (strlen($encoded) > $maxOutputBytes) {
        fwrite(STDERR, "AST JSON output size (" . strlen($encoded) . " bytes) exceeds limit ({$maxOutputBytes} bytes).\n");
        return 4;
    }

    echo $encoded . "\n";
    return 0;
}

exit(main());
