<?php

declare(strict_types=1);

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Name;
use PhpParser\Node\Scalar;
use PhpParser\Node\Stmt;

/** Bounded, method-local facts for Laravel HTTP arguments. No PHP is evaluated. */
final class OutboundFlow
{
    private const MAX_NODES = 2048;
    private const MAX_DEPTH = 12;
    // Locality walks count Arg and ArrayItem wrappers in addition to expression depth.
    private const MAX_LOCALITY_DEPTH = 16;
    private const MAX_LOCALS = 64;
    private const MAX_ALTERNATIVES = 4;
    private const MAX_ANCHORS = 16;
    private const MAX_HEADERS = 32;
    private const MAX_PAYLOAD_PATHS = 64;
    private const METHODS = ['get', 'post', 'put', 'patch', 'delete', 'head'];
    private const CHAIN = ['withheaders', 'withheader', 'withtoken', 'replaceheaders', 'baseurl',
        'acceptjson', 'asjson', 'asform', 'accept', 'contenttype', 'timeout', 'connecttimeout'];
    private const RESPONSE_ACCESSORS = ['json', 'status', 'body', 'successful', 'failed'];
    private int $remaining = self::MAX_NODES;
    private bool $exhausted = false;
    private bool $nonlocal = false;
    private array $calls = [];
    private array $localCalls = [];
    private int $conditionalDepth = 0;
    private array $initialStrings = [];
    private array $literalOrigins = [];
    private bool $unsafeBindings = false;
    private bool $hasHttpFake = false;

    public function __construct(
        private Closure $resolveClass, private Closure $configKey, private Closure $isFunction,
        private array $httpProperties = [],
        private ?string $methodClass = null,
    ) {
    }

    public function analyse(array $statements, array $params): bool
    {
        foreach ($params as $param) {
            $this->nonlocal = $this->nonlocal || $param->byRef;
            if (!$param->byRef && !$param->variadic && $param->type instanceof Node\Identifier
                && strtolower($param->type->toString()) === 'string'
                && $param->var instanceof Expr\Variable && is_string($param->var->name)) {
                $this->initialStrings[$param->var->name] = true;
            }
        }
        // Restrict type proof to an entry guard followed directly by the outgoing return.
        if (count($statements) !== 2 || !$statements[0] instanceof Stmt\If_
            || !$statements[1] instanceof Stmt\Return_) {
            $this->initialStrings = [];
        }
        // Only a top-level, single assignment may dominate a later concatenation.
        // Remember candidates before checking every use, including uses before assignment.
        foreach ($statements as $statement) {
            $assign = $statement instanceof Stmt\Expression ? $statement->expr : null;
            if ($assign instanceof Expr\Assign && $assign->var instanceof Expr\Variable
                && is_string($assign->var->name) && !isSensitiveKeyName($assign->var->name)
                && $assign->expr instanceof Scalar\String_ && strlen($assign->expr->value) <= 300
                && preg_match('~^https?://~i', $assign->expr->value)
                && self::safeTarget($assign->expr->value) === $assign->expr->value
                && count($this->literalOrigins) < self::MAX_LOCALS) {
                $this->literalOrigins[$assign->var->name] = $assign;
            }
        }
        foreach ($statements as $statement) {
            $this->checkLocality($statement, 0);
        }
        $this->block($statements, [], 0);
        foreach ($this->calls as [$call, $facts]) {
            if ($this->exhausted) {
                $facts = self::unknown('flow_budget_exhausted');
            } elseif ($this->nonlocal) {
                $facts = self::unknown('unsupported_control_flow');
            }
            $call->setAttribute('outbound_flow', $facts);
        }
        if (!$this->exhausted && !$this->nonlocal) {
            foreach ($this->localCalls as [$call, $receiver, $isThis, $direct]) {
                $call->setAttribute('receiver_root_class', $receiver);
                if ($direct) {
                    $call->setAttribute('local_receiver_class', $receiver);
                    $call->setAttribute('local_receiver_is_this', $isThis);
                }
            }
        }
        return $this->exhausted;
    }

    private function checkLocality(Node $node, int $depth, ?Node $parent = null): void
    {
        if (!$this->spend($depth, self::MAX_LOCALITY_DEPTH) || $this->nonlocal) {
            return;
        }
        // Discard on aliases, writes, arguments that could escape by reference, and
        // anything capable of changing a local by name. Never carry payload or auth facts.
        if ($node instanceof Expr\Variable) {
            if (!is_string($node->name)) {
                $this->unsafeBindings = true;
            } elseif (isset($this->literalOrigins[$node->name])
                && $this->literalOrigins[$node->name]->var !== $node
                && !$parent instanceof Expr\BinaryOp\Concat) {
                unset($this->literalOrigins[$node->name]);
            }
        }
        if ($node instanceof Expr\Include_ || $node instanceof Expr\Eval_
            || ($node instanceof Expr\FuncCall && (!$node->name instanceof Name
                || ($this->isFunction)($node->name, 'extract')
                || strtolower($node->name->getLast()) === 'extract'))) {
            $this->unsafeBindings = true;
        }
        if ($node instanceof Expr\AssignRef || $node instanceof Stmt\Global_ || $node instanceof Stmt\Static_
            || $node instanceof Stmt\Goto_ || $node instanceof Stmt\Label_
            || $node instanceof Stmt\Foreach_ && $node->byRef
            || $node instanceof Node\ClosureUse && $node->byRef) {
            $this->nonlocal = true;
            return;
        }
        if ($node instanceof Expr\Closure) {
            foreach ($node->uses as $use) {
                $this->checkLocality($use, $depth + 1);
            }
        }
        if ($node instanceof Node\FunctionLike || $node instanceof Stmt\ClassLike) {
            return;
        }
        // Fake registrations may be conditional or use wildcard URL patterns. Keep
        // request shape for inspection, but don't infer a real dispatch in this scope.
        if ($node instanceof Expr\StaticCall && $node->class instanceof Name
            && $node->name instanceof Node\Identifier
            && in_array(strtolower($node->name->toString()), ['fake', 'fakesequence'], true)
            && strtolower(($this->resolveClass)($node->class) ?? '') === 'illuminate\support\facades\http') {
            $this->hasHttpFake = true;
        }
        foreach ($node->getSubNodeNames() as $name) {
            $children = $node->$name;
            foreach (is_array($children) ? $children : [$children] as $child) {
                if ($child instanceof Node) {
                    $this->checkLocality($child, $depth + 1, $node);
                }
            }
        }
    }

    private function spend(int $depth, int $limit = self::MAX_DEPTH): bool
    {
        if (--$this->remaining < 0 || $depth > $limit) {
            $this->exhausted = true;
        }
        return !$this->exhausted;
    }

    private static function location(Node $node, ?string $variable = null): array
    {
        return ['line_start' => max(1, $node->getStartLine()), 'line_end' => max(1, $node->getEndLine()),
            'variable' => $variable !== null && strlen($variable) <= 128 && !isSensitiveKeyName($variable)
                ? $variable : null];
    }

    private function unique(array $items): array
    {
        $result = [];
        foreach ($items as $item) {
            $result[serialize($item)] = $item;
            if (count($result) > self::MAX_ANCHORS) {
                $this->exhausted = true;
                return [];
            }
        }
        return array_values($result);
    }

    /** A value is a set of URL alternatives or a set of headers common to every live path. */
    private function join(array $branches): ?array
    {
        $live = array_values(array_filter($branches, static fn ($branch) => $branch !== null));
        if ($live === []) {
            return null;
        }
        $keys = array_unique(array_merge(...array_map('array_keys', $live)));
        if (count($keys) > self::MAX_LOCALS) {
            $this->exhausted = true;
            return [];
        }
        $result = [];
        foreach ($keys as $key) {
            $values = array_map(static fn ($branch) => $branch[$key] ?? null, $live);
            $known = array_values(array_filter($values));
            $kind = $known[0]['kind'];
            if (array_filter($known, static fn ($v) => $v['kind'] !== $kind)) {
                continue;
            }
            if ($kind === 'object') {
                if (count($known) === count($values) && count(array_unique(array_column($known, 'class'))) === 1) {
                    $receiver = $known[0];
                    // The PHP class can be certain while the receiver's base URI is unknown.
                    $baseUri = $receiver['base_uri'] ?? null;
                    foreach ($known as $value) {
                        if (($value['base_uri'] ?? null) !== $baseUri) {
                            unset($receiver['base_uri']);
                            break;
                        }
                    }
                    $result[$key] = $receiver;
                }
            } elseif ($kind === 'guard') {
                if (count($known) === count($values)) {
                    $result[$key] = $known[0];
                    $result[$key]['anchors'] = $this->unique(array_merge(...array_column($known, 'anchors')));
                }
            } elseif ($kind === 'headers') {
                if (count($known) !== count($values)) {
                    continue;
                }
                $headers = $known[0]['headers'];
                $payload = $known[0]['payload'];
                $complete = true;
                foreach ($known as $value) {
                    $complete = $complete && $value['complete']
                        && array_keys($headers) === array_keys($value['headers']);
                    $headers = array_intersect_key($headers, $value['headers']);
                    $payload = array_intersect_key($payload, $value['payload']);
                    foreach ($payload as $path => $anchors) {
                        $payload[$path] = $this->unique([...$anchors, ...$value['payload'][$path]]);
                    }
                    foreach ($headers as $name => $anchors) {
                        $headers[$name] = $this->unique([...$anchors, ...$value['headers'][$name]]);
                    }
                }
                $result[$key] = self::arrayValue($headers, $complete, $payload);
            } else {
                $result[$key] = $this->combineUrls($values);
            }
        }
        return $result;
    }

    private static function arrayValue(array $headers, bool $complete, array $payload): array
    {
        return ['kind' => 'headers', 'headers' => $headers, 'complete' => $complete, 'payload' => $payload];
    }

    private static function url(string $value, ?string $config = null): array
    {
        return ['kind' => 'url', 'variants' => [['value' => $value, 'config_key' => $config, 'assignments' => []]],
            'unknown' => false];
    }

    private function combineUrls(array $values): array
    {
        $variants = [];
        $unknown = false;
        foreach ($values as $v) {
            $unknown = $unknown || $v === null || $v['unknown'];
            foreach ($v['variants'] ?? [] as $candidate) {
                $key = serialize([$candidate['value'], $candidate['config_key']]);
                $candidate['assignments'] = $this->unique([
                    ...($variants[$key]['assignments'] ?? []), ...$candidate['assignments'],
                ]);
                $variants[$key] = $candidate;
            }
        }
        if (count($variants) > self::MAX_ALTERNATIVES) {
            $this->exhausted = true;
            return ['kind' => 'url', 'variants' => [], 'unknown' => true];
        }
        return ['kind' => 'url', 'variants' => array_values($variants), 'unknown' => $unknown];
    }

    private static function argument(
        Expr\MethodCall|Expr\StaticCall|Expr\FuncCall|Expr\New_ $call, int $position
    ): ?Expr
    {
        $arg = $call->args[$position] ?? null;
        return $arg instanceof Node\Arg && $arg->name === null && !$arg->unpack && !$arg->byRef
            ? $arg->value : null;
    }

    private static function headerName(?Expr $expr): ?string
    {
        return $expr instanceof Scalar\String_ && preg_match('/^[A-Za-z0-9_-]{1,100}$/D', $expr->value)
            ? strtolower($expr->value) : null;
    }

    private function value(?Expr $expr, array $locals, int $depth = 0): ?array
    {
        if ($expr === null || !$this->spend($depth)) {
            return null;
        }
        if ($expr instanceof Scalar\String_ && strlen($expr->value) <= 300) {
            return self::url($expr->value);
        }
        if ($expr instanceof Expr\Variable && is_string($expr->name)) {
            return $locals[$expr->name] ?? null;
        }
        if ($expr instanceof Expr\Cast\String_) {
            return $this->value($expr->expr, $locals, $depth + 1);
        }
        if ($expr instanceof Expr\FuncCall && $expr->name instanceof Name) {
            $key = ($this->configKey)($expr);
            if ($key !== null) {
                return self::url('{dyn}', $key);
            }
            $trim = self::argument($expr, 1);
            if (($this->isFunction)($expr->name, 'rtrim') && count($expr->args) === 2
                && $trim instanceof Scalar\String_ && $trim->value === '/') {
                $value = $this->value(self::argument($expr, 0), $locals, $depth + 1);
                if (($value['kind'] ?? null) === 'url') {
                    foreach ($value['variants'] as &$candidate) {
                        $candidate['value'] = rtrim($candidate['value'], '/');
                    }
                    return $value;
                }
            }
            return null;
        }
        if ($expr instanceof Expr\BinaryOp\Concat) {
            $left = $this->value($expr->left, $locals, $depth + 1);
            $right = $this->value($expr->right, $locals, $depth + 1);
            if (($left['kind'] ?? null) !== 'url') {
                return null;
            }
            $joined = [];
            $incomplete = $left['unknown'] || ($right['unknown'] ?? false);
            foreach ($left['variants'] as $a) {
                $tails = ($right['kind'] ?? null) === 'url' ? $right['variants'] : [];
                // A dynamic suffix is useful only after a path has already begun.
                if ($tails === [] && preg_match('~^(?:https?://[^/]+|\{dyn\})/~i', $a['value'])) {
                    $tails = self::url('{dyn}')['variants'];
                }
                if ($tails === []) {
                    $incomplete = true;
                }
                foreach ($tails as $b) {
                    $value = $a['value'] . $b['value'];
                    if (strlen($value) > 300 || $b['config_key'] !== null) {
                        $incomplete = true;
                        continue;
                    }
                    $joined[] = ['kind' => 'url', 'unknown' => false, 'variants' => [[
                        'value' => $value, 'config_key' => $a['config_key'],
                        'assignments' => $this->unique([...$a['assignments'], ...$b['assignments']]),
                    ]]];
                }
            }
            // A representable pair does not rule out the pairs we could not resolve.
            if ($incomplete) {
                $joined[] = null;
            }
            return $this->combineUrls($joined);
        }
        if ($expr instanceof Expr\Array_) {
            $headers = [];
            $complete = true;
            if (count($expr->items) > self::MAX_HEADERS) {
                $this->exhausted = true;
                return null;
            }
            foreach ($expr->items as $item) {
                $key = self::headerName($item->key);
                if ($key === null || $item->unpack || $item->byRef) {
                    $headers = [];
                    $complete = false;
                    continue;
                }
                $headers[$key] = [self::location($item)];
            }
            return self::arrayValue($headers, $complete, $this->payloadShape($expr, $locals, $depth));
        }
        return null;
    }

    /** Only describe keys on every represented item. Source values are never emitted. */
    private function payloadShape(Expr\Array_ $array, array $locals, int $depth): array
    {
        $fields = [];
        foreach ($array->items as $item) {
            if (!$this->spend($depth)) {
                return [];
            }
            $name = $this->payloadKey($item->key);
            if ($name === null || $item->unpack || $item->byRef) {
                return [];
            }
            $this->replacePayloadField($fields, $name, $item->value, $locals, $depth, self::location($item));
        }
        return $fields;
    }

    private function payloadKey(?Expr $key): ?string
    {
        return $key instanceof Scalar\String_ && preg_match('/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/D', $key->value)
            ? $key->value : null;
    }

    private function replacePayloadField(
        array &$fields, string $name, Expr $value, array $locals, int $depth, array $anchor,
    ): void {
        foreach (array_keys($fields) as $path) {
            if (str_starts_with($path, "$name.") || str_starts_with($path, "{$name}[].")) {
                unset($fields[$path]);
            }
        }
        $fields[$name] = [$anchor];
        $prefix = "$name.";
        $mapped = $value instanceof Expr\FuncCall ? $this->mappedArray($value) : null;
        if ($mapped !== null) {
            [$value] = $mapped;
            $prefix = "{$name}[].";
            // Callback locals have their own scope.
            $locals = [];
        }
        $children = $value instanceof Expr\Array_
            ? $this->payloadShape($value, $locals, $depth + 1)
            : ($value instanceof Expr\Variable && is_string($value->name)
                ? ($locals[$value->name]['payload'] ?? []) : []);
        foreach ($children as $path => $anchors) {
            $field = $prefix . $path;
            if (strlen($field) > 256 || count($fields) >= self::MAX_PAYLOAD_PATHS) {
                $this->exhausted = true;
                return;
            }
            $fields[$field] = $this->unique([$anchor, ...$anchors]);
        }
    }

    private function mappedArray(Expr\FuncCall $call): ?array
    {
        if (!$call->name instanceof Name || !($this->isFunction)($call->name, 'array_map')
            || count($call->args) !== 2) {
            return null;
        }
        $mapper = self::argument($call, 0);
        $input = self::argument($call, 1);
        if (!($mapper instanceof Expr\Closure || $mapper instanceof Expr\ArrowFunction)
            || $input === null || count($mapper->params) !== 1
            || $mapper->params[0]->byRef || $mapper->params[0]->variadic || $mapper->byRef) {
            return null;
        }
        $body = $mapper instanceof Expr\ArrowFunction ? $mapper->expr : null;
        if ($mapper instanceof Expr\Closure && $mapper->uses === [] && count($mapper->stmts) === 1
            && $mapper->stmts[0] instanceof Stmt\Return_) {
            $body = $mapper->stmts[0]->expr;
        }
        return $body instanceof Expr\Array_ ? [$body, $input] : null;
    }

    private function block(array $stmts, array $locals, int $depth): ?array
    {
        foreach ($stmts as $stmt) {
            if (!$this->spend($depth)) {
                return [];
            }
            if ($stmt instanceof Stmt\If_) {
                $this->conditionalDepth++;
                $this->visit($stmt->cond, $locals, $depth + 1);
                $branches = [$this->block($stmt->stmts, $locals, $depth + 1)];
                foreach ($stmt->elseifs as $branch) {
                    $this->visit($branch->cond, $locals, $depth + 1);
                    $branches[] = $this->block($branch->stmts, $locals, $depth + 1);
                }
                foreach ($this->exitGuards($stmt) as $guard) {
                    [$root, $path, $rule] = $guard;
                    $key = "@guard:$root:$path:$rule";
                    $locals[$key] = ['kind' => 'guard', 'root' => $root, 'path' => $path, 'rule' => $rule,
                        'anchors' => [self::location($stmt->cond)]];
                }
                $branches[] = $stmt->else ? $this->block($stmt->else->stmts, $locals, $depth + 1) : $locals;
                $this->conditionalDepth--;
                $locals = $this->join($branches);
                if ($locals === null) {
                    return null;
                }
            } elseif ($stmt instanceof Stmt\Expression || $stmt instanceof Stmt\Return_) {
                $expr = $stmt->expr;
                if ($expr !== null) {
                    $this->visit($expr, $locals, $depth + 1);
                }
                if ($stmt instanceof Stmt\Return_ || $expr instanceof Expr\Throw_) {
                    return null;
                }
            } elseif ($stmt instanceof Stmt\TryCatch) {
                // The try body is entered normally. Neither handlers nor finally
                // can inherit definite assignments across exceptional exits.
                $this->block($stmt->stmts, $locals, $depth + 1);
                $locals = [];
            } elseif (!$stmt instanceof Stmt\Nop) {
                // Loops, goto, dynamic scopes and reference mutations have no transfer rule.
                $locals = [];
            }
        }
        return $locals;
    }

    private function exitGuards(Stmt\If_ $stmt): array
    {
        if ($stmt->else || $stmt->elseifs) return [];
        if (!$stmt->cond instanceof Expr\BinaryOp\BooleanOr) {
            return array_filter([$this->continuationGuard($stmt)]);
        }
        // Only two independent, pure blank-string checks followed by the same exit.
        $guards = [];
        foreach ([$stmt->cond->left,$stmt->cond->right] as $test) {
            $part = clone $stmt;
            $part->cond = $test;
            $guard = $this->continuationGuard($part);
            if (!$guard || $guard[2] !== 'nonblank_string') return [];
            $guards[]=$guard;
        }
        return $guards;
    }

    private function continuationGuard(Stmt\If_ $stmt): ?array
    {
        if (count($stmt->stmts) !== 1) {
            return null;
        }
        $exit = $stmt->stmts[0];
        if (!$exit instanceof Stmt\Return_
            && !($exit instanceof Stmt\Expression && $exit->expr instanceof Expr\Throw_)) {
            return null;
        }
        $condition = $stmt->cond;
        if ($condition instanceof Expr\BinaryOp\Identical
            && $condition->right instanceof Scalar\String_ && $condition->right->value === ''
            && $condition->left instanceof Expr\FuncCall && $condition->left->name instanceof Name
            && ($this->isFunction)($condition->left->name, 'trim')
            && count($condition->left->args) === 1 && $this->conditionalDepth === 1) {
            $operand = self::argument($condition->left, 0);
            if (!$operand instanceof Expr\Variable || !is_string($operand->name)
                || !isset($this->initialStrings[$operand->name])) {
                return null;
            }
            $rule = 'nonblank_string';
        } elseif ($condition instanceof Expr\Empty_) {
            $operand = $condition->expr;
            $rule = 'nonempty';
        } elseif ($condition instanceof Expr\BooleanNot && $condition->expr instanceof Expr\FuncCall
            && $condition->expr->name instanceof Name
            && ($this->isFunction)($condition->expr->name, 'is_int')
            && count($condition->expr->args) === 1) {
            $operand = self::argument($condition->expr, 0);
            $rule = 'integer';
        } else {
            return null;
        }
        $path = '';
        while ($operand instanceof Expr\ArrayDimFetch && strlen($path) <= 128) {
            if ($operand->dim instanceof Scalar\Int_ && 0 <= $operand->dim->value && $operand->dim->value < 1000) {
                $path = "[{$operand->dim->value}]" . $path;
            } elseif (($key = $this->payloadKey($operand->dim)) !== null) {
                $path = ".$key" . $path;
            } else {
                return null;
            }
            $operand = $operand->var;
        }
        return $operand instanceof Expr\Variable && is_string($operand->name)
            && strlen($path) <= 128 && !isSensitiveKeyName($operand->name)
            ? [$operand->name, $path, $rule] : null;
    }

    private function visit(Node $node, array &$locals, int $depth): void
    {
        if ($node instanceof Expr\CallLike && $node->isPartialFunctionApplication()) {
            return;
        }
        if (!$this->spend($depth) || $node instanceof Node\FunctionLike || $node instanceof Stmt\ClassLike) {
            return;
        }
        if ($node instanceof Expr\Assign) {
            if ($node->var instanceof Expr\Variable && is_string($node->var->name)
                && $node->expr instanceof Expr\New_ && $node->expr->class instanceof Name) {
                // Construction may run unknown code. Keep only the new local receiver.
                $receiver = ($this->resolveClass)($node->expr->class);
                $object = ['kind' => 'object', 'class' => $receiver];
                if (strtolower($receiver ?? '') === 'guzzlehttp\client'
                    && ($options = self::argument($node->expr, 0)) instanceof Expr\Array_) {
                    foreach ($options->items as $item) {
                        if (!$item->key instanceof Scalar\String_ || $item->unpack || $item->byRef) {
                            unset($object['base_uri']);
                            break;
                        }
                        if ($item->key->value === 'base_uri') {
                            $object['base_uri'] = $item->value instanceof Scalar\String_
                                ? $item->value->value : null;
                        }
                    }
                }
                $locals = $receiver === null ? [] : [$node->var->name => $object];
                return;
            }
            $value = $this->value($node->expr, $locals);
            $this->visit($node->expr, $locals, $depth + 1);
            $this->assign($node, $value, $locals);
            return;
        }
        if ($node instanceof Expr\StaticCall || $node instanceof Expr\MethodCall) {
            $node->setAttribute('dispatch_path', $this->conditionalDepth ? 'conditional' : 'direct');
            if ($node instanceof Expr\MethodCall && $node->name instanceof Node\Identifier) {
                $root = $node->var;
                for ($hops = 0; $root instanceof Expr\MethodCall && $hops < 12; $hops++) {
                    $root = $root->var;
                }
                if ($root instanceof Expr\Variable && is_string($root->name)) {
                    $receiver = $root->name;
                    $direct = $root === $node->var;
                    if (($locals[$receiver]['kind'] ?? null) === 'object') {
                        $this->localCalls[] = [$node, $locals[$receiver]['class'], false, $direct];
                        $method = strtolower($node->name->toString());
                        if ($direct && strtolower($locals[$receiver]['class']) === 'guzzlehttp\client'
                            && ($method === 'request' || in_array($method, self::METHODS, true))) {
                            $verb = $method === 'request' ? self::argument($node, 0) : null;
                            $httpMethod = $method === 'request'
                                ? ($verb instanceof Scalar\String_ ? strtolower($verb->value) : '') : $method;
                            if (in_array($httpMethod, self::METHODS, true)) {
                                $node->setAttribute('guzzle_verb', strtoupper($httpMethod));
                                $node->setAttribute('guzzle_base_uri', $locals[$receiver]['base_uri'] ?? null);
                                $this->calls[] = [$node, $this->facts($node, [[$method, $node]], $locals)];
                            }
                            $locals = [];
                            return;
                        }
                    } elseif ($receiver === 'this' && $this->methodClass !== null) {
                        $this->localCalls[] = [$node, $this->methodClass, true, $direct];
                    }
                }
            }
            $chain = $this->chain($node);
            if ($chain !== [] && in_array($chain[array_key_last($chain)][0], self::METHODS, true)) {
                if ($this->hasHttpFake) {
                    $node->setAttribute('dispatch_path', 'unresolved');
                }
                $this->calls[] = [$node, $this->facts($node, $chain, $locals)];
                // Do not infer argument effects or a dispatch order within an HTTP chain.
                if (!$this->pure($node)) {
                    $locals = [];
                }
                return;
            }
            if ($node instanceof Expr\MethodCall && $node->name instanceof Node\Identifier
                && (in_array(strtolower($node->name->toString()), self::RESPONSE_ACCESSORS, true)
                    || (strtolower($node->name->toString()) === 'throw' && !$node->args))) {
                $this->visit($node->var, $locals, $depth + 1);
                $locals = [];
                return;
            }
        }
        // Short-circuiting and unsupported evaluations may change locals in unknown order.
        if (!$this->pure($node)) {
            $locals = [];
        }
    }

    private function pure(Node $node, int $depth = 0): bool
    {
        if (!$this->spend($depth)) {
            return false;
        }
        if ($node instanceof Expr\FuncCall) {
            if (($mapped = $this->mappedArray($node)) !== null) {
                return $this->pure($mapped[0], $depth + 1) && $this->pure($mapped[1], $depth + 1);
            }
            $name = $node->name instanceof Name ? strtolower($node->name->toString()) : '';
            if (!in_array($name, ['config','rtrim','rawurlencode','is_int','is_string','is_array','trim','count'], true)
                || !($this->isFunction)($node->name, $name)) {
                return false;
            }
        } elseif ($node instanceof Expr\StaticCall || $node instanceof Expr\MethodCall) {
            if ($this->chain($node) === []) {
                return false;
            }
        } elseif ($node instanceof Expr\Variable && !is_string($node->name)
            || $node instanceof Expr\Assign || $node instanceof Expr\AssignOp || $node instanceof Expr\AssignRef
            || $node instanceof Expr\PreInc || $node instanceof Expr\PostInc
            || $node instanceof Expr\PreDec || $node instanceof Expr\PostDec
            || $node instanceof Expr\Include_ || $node instanceof Expr\Eval_ || $node instanceof Expr\New_
            || $node instanceof Expr\Yield_ || $node instanceof Expr\YieldFrom
            || $node instanceof Node\Arg && ($node->byRef || $node->unpack)) {
            return false;
        }
        if ($node instanceof Node\FunctionLike) {
            // Creating a closure does not execute it, but a by-reference capture can escape.
            return false;
        }
        foreach ($node->getSubNodeNames() as $name) {
            $children = $node->$name;
            foreach (is_array($children) ? $children : [$children] as $child) {
                if ($child instanceof Node && !$this->pure($child, $depth + 1)) {
                    return false;
                }
            }
        }
        return true;
    }

    private function assign(Expr\Assign $node, ?array $value, array &$locals): void
    {
        $var = $node->var;
        $root = $var;
        while ($root instanceof Expr\ArrayDimFetch) {
            $root = $root->var;
        }
        if ($root instanceof Expr\Variable && is_string($root->name)) {
            foreach ($locals as $key => $fact) {
                if ($fact['kind'] === 'guard' && $fact['root'] === $root->name) {
                    unset($locals[$key]);
                }
            }
        }
        if ($var instanceof Expr\Variable && is_string($var->name)) {
            if ($value === null || isSensitiveKeyName($var->name) || !$this->pure($node->expr)) {
                unset($locals[$var->name]);
                return;
            }
            if (!isset($locals[$var->name]) && count($locals) >= self::MAX_LOCALS) {
                $this->exhausted = true;
                return;
            }
            if ($value['kind'] === 'url') {
                foreach ($value['variants'] as &$candidate) {
                    $candidate['assignments'] = $this->unique([...$candidate['assignments'],
                        self::location($node, $var->name)]);
                }
            } elseif ($value['kind'] === 'headers') {
                foreach ($value['headers'] as &$anchors) {
                    $anchors = $this->unique([...$anchors, self::location($node, $var->name)]);
                }
                unset($anchors);
                foreach ($value['payload'] as &$anchors) {
                    $anchors = $this->unique([...$anchors, self::location($node, $var->name)]);
                }
            }
            $locals[$var->name] = $value;
            return;
        }
        if ($var instanceof Expr\ArrayDimFetch && $var->var instanceof Expr\Variable
            && is_string($var->var->name) && ($locals[$var->var->name]['kind'] ?? null) === 'headers') {
            $name = self::headerName($var->dim);
            if ($name !== null && $this->pure($node->expr)) {
                $locals[$var->var->name]['headers'][$name] = [self::location($node, $var->var->name)];
                $field = $this->payloadKey($var->dim);
                if ($field !== null) {
                    $payload = &$locals[$var->var->name]['payload'];
                    $this->replacePayloadField($payload, $field, $node->expr, $locals, 0,
                        self::location($node, $var->var->name));
                }
                if (count($locals[$var->var->name]['headers']) > self::MAX_HEADERS) {
                    $this->exhausted = true;
                }
                return;
            }
            unset($locals[$var->var->name]);
            return;
        }
        $locals = [];
    }

    private function chain(Expr\MethodCall|Expr\StaticCall $node): array
    {
        $calls = [];
        for ($i = 0; $i < 12 && ($node instanceof Expr\MethodCall || $node instanceof Expr\StaticCall); $i++) {
            if ($node->isPartialFunctionApplication()) {
                return [];
            }
            $name = $node->name instanceof Node\Identifier ? strtolower($node->name->toString()) : '';
            // A literal retry count and delay preserve the constructed request.
            // A callback can mutate it between attempts, so keep that case unknown.
            if ($name === 'retry') {
                if (LaravelTransport::attempts($node->args) === null) return [];
            } elseif (!in_array($name, [...self::METHODS, ...self::CHAIN], true)) {
                return [];
            }
            $calls[] = [$name, $node];
            if ($node->getAttribute('resolved_builder')) return array_reverse($calls);
            if ($node instanceof Expr\StaticCall) {
                return $node->class instanceof Name
                    && strtolower(($this->resolveClass)($node->class) ?? '')
                        === 'illuminate\support\facades\http' ? array_reverse($calls) : [];
            }
            if ($this->isInjectedHttp($node->var)) {
                return array_reverse($calls);
            }
            $node = $node->var;
        }
        return [];
    }

    private function isInjectedHttp(Expr $receiver): bool
    {
        return $receiver instanceof Expr\PropertyFetch && $receiver->name instanceof Node\Identifier
            && $receiver->var instanceof Expr\Variable && $receiver->var->name === 'this'
            && isset($this->httpProperties[$receiver->name->toString()]);
    }

    private static function safeTarget(string $value): ?string
    {
        $value = explode('?', explode('#', $value, 2)[0], 2)[0];
        if (preg_match('~^(?:https?://|\{dyn\}|/)~i', $value) !== 1
            || preg_match('/[\x00-\x20\x7f\\\\]/', $value)
            || redactSnippet($value) !== $value) {
            return null;
        }
        if (preg_match('~^https?://~i', $value)) {
            $url = parse_url($value);
            if (!$url || !isset($url['host']) || isset($url['user']) || isset($url['pass'])
                || preg_match('/^[A-Za-z0-9.:\[\]-]+$/D', $url['host']) !== 1) {
                return null;
            }
        }
        return $value;
    }

    public static function unknown(string $reason): array
    {
        return ['target' => null, 'origin_certainty' => 'unknown', 'alternatives' => [],
            'header_sources' => (object) [], 'headers_complete' => false, 'uncertainty' => [$reason],
            'payload_sources' => (object) [], 'payload_complete' => false,
            'payload_guards' => [],
            'config_key' => null, 'bearer' => false];
    }

    private function facts(Expr\MethodCall|Expr\StaticCall $node, array $chain, array $locals): array
    {
        // Builder arguments can also call unknown code before dispatch.
        foreach ($chain as [, $call]) {
            foreach ($call->args as $arg) {
                if ($arg instanceof Node\Arg && !$this->pure($arg)) {
                    $locals = [];
                    break 2;
                }
            }
        }
        $guzzle = $node->hasAttribute('guzzle_verb');
        $urlIndex = $guzzle && strtolower($node->name->toString()) === 'request' ? 1 : 0;
        $argument = self::argument($node, $urlIndex);
        $url = $this->value($argument, $locals);
        if ($url === null && !$guzzle && !$this->unsafeBindings
            && $argument instanceof Expr\BinaryOp\Concat
            && $argument->left instanceof Expr\Variable && is_string($argument->left->name)
            && $argument->right instanceof Scalar\String_ && str_starts_with($argument->right->value, '/')) {
            $name = $argument->left->name;
            $binding = $this->literalOrigins[$name] ?? null;
            if ($binding && $binding->getEndFilePos() >= 0
                && $binding->getEndFilePos() < $node->getStartFilePos()) {
                $origin = [];
                $this->assign($binding, self::url($binding->expr->value), $origin);
                $url = $this->value($argument, $origin);
            }
        }
        $payload = [];
        $payloadComplete = false;
        $guards = [];
        if (!$guzzle && in_array(strtolower($node->name->toString()), ['post', 'put', 'patch'], true)) {
            $argument = self::argument($node, 1);
            if ($argument instanceof Expr\Array_) {
                $payloadComplete = true;
                foreach ($argument->items as $entry) {
                    if ($entry->unpack || $entry->byRef || $this->payloadKey($entry->key) === null) {
                        $payloadComplete = false;
                        break;
                    }
                }
            }
            if ($argument !== null && $this->pure($argument)) {
                $shape = $this->value($argument, $locals);
                $payload = $shape['payload'] ?? [];
                if ($argument instanceof Expr\Variable && ($shape['complete'] ?? false) && $payload !== []) {
                    $payloadComplete = true;
                }
                if ($argument instanceof Expr\Array_) {
                    $bindings = [];
                    foreach ($argument->items as $item) {
                        $field = $this->payloadKey($item->key);
                        if ($field !== null && isset($payload[$field])) {
                            $bindings[$field] = $item->value;
                        }
                    }
                    foreach ($bindings as $field => $value) {
                        if (!$value instanceof Expr\Variable || !is_string($value->name)) {
                            continue;
                        }
                        foreach ($locals as $fact) {
                            if ($fact['kind'] === 'guard' && $fact['root'] === $value->name) {
                                if (count($guards) >= self::MAX_PAYLOAD_PATHS) {
                                    $this->exhausted = true;
                                    return self::unknown('flow_budget_exhausted');
                                }
                                $guards[] = ['path' => $field . $fact['path'], 'rule' => $fact['rule'],
                                    'anchors' => $fact['anchors']];
                            }
                        }
                    }
                }
            }
        }
        $headers = [];
        $complete = true;
        $bearer = false;
        $base = null;
        $baseSet = false;
        if ($guzzle && ($options = self::argument($node, $urlIndex + 1)) instanceof Expr\Array_
            && $this->pure($options)) {
            $otherBody = false;
            foreach ($options->items as $option) {
                if (!$option->key instanceof Scalar\String_ || $option->unpack || $option->byRef) {
                    $payloadComplete = false;
                    $headers = $payload = [];
                    break;
                }
                if ($option->key->value === 'headers') {
                    $headers = $this->value($option->value, $locals)['headers'] ?? [];
                } elseif ($option->key->value === 'json') {
                    $shape = $this->value($option->value, $locals);
                    $payload = $shape['payload'] ?? [];
                    $payloadComplete = $option->value instanceof Expr\Array_ &&
                        (($shape['complete'] ?? false) && ($payload !== [] || !$option->value->items));
                } elseif (in_array($option->key->value, ['body', 'form_params', 'multipart'], true)) {
                    $otherBody = true;
                }
            }
            if ($otherBody) {
                $payloadComplete = false;
                $payload = [];
            }
        }
        foreach ($chain as [$name, $call]) {
            $arg = self::argument($call, 0);
            if ($name === 'baseurl') {
                $baseSet = true;
                $base = $this->value($arg, $locals);
            } elseif (in_array($name, ['withheaders','replaceheaders'], true)) {
                $value = $this->value($arg, $locals);
                $known = ($value['kind'] ?? null) === 'headers';
                if (!$known || !$value['complete']) {
                    $headers = [];
                    $bearer = false;
                }
                if ($known) {
                    $headers = array_replace($headers, $value['headers']);
                    if (isset($value['headers']['authorization'])) {
                        $bearer = false;
                    }
                }
                $complete = $complete && $known && $value['complete'];
            } elseif ($name === 'withheader') {
                $header = self::headerName($arg);
                if ($header === null) {
                    $headers = [];
                    $bearer = $complete = false;
                } else {
                    $headers[$header] = [self::location($call)];
                    $bearer = $bearer && $header !== 'authorization';
                }
            } elseif ($name === 'withtoken' && $arg !== null) {
                $headers['authorization'] = [self::location($call)];
                $scheme = self::argument($call, 1);
                $bearer = !isset($call->args[1])
                    || ($scheme instanceof Scalar\String_ && strtolower($scheme->value) === 'bearer');
            }
        }
        if (count($headers) > self::MAX_HEADERS) {
            $this->exhausted = true;
            return self::unknown('flow_budget_exhausted');
        }
        $variants = ($url['kind'] ?? null) === 'url' ? $url['variants'] : [];
        $unknown = ($url['kind'] ?? null) !== 'url' || $url['unknown'];
        $targets = [];
        foreach ($variants as $candidate) {
            if ($guzzle && str_starts_with($candidate['value'], '/')) {
                $uri = $node->getAttribute('guzzle_base_uri');
                if (!str_starts_with($candidate['value'], '//') && is_string($uri)
                    && preg_match('~^https?://[^/?#]+~i', $uri, $origin)) {
                    $candidate['value'] = $origin[0] . $candidate['value'];
                } else {
                    $unknown = true;
                }
            }
            $effective = [$candidate];
            if (str_starts_with($candidate['value'], '/') && $baseSet) {
                $effective = [];
                $unknown = $unknown || ($base['kind'] ?? null) !== 'url' || $base['unknown'];
                foreach ($base['variants'] ?? [] as $prefix) {
                    $effective[] = [
                        'value' => rtrim($prefix['value'], '/') . '/' . ltrim($candidate['value'], '/'),
                        'config_key' => $prefix['config_key'],
                        'assignments' => $this->unique([...$prefix['assignments'], ...$candidate['assignments']]),
                    ];
                }
            }
            foreach ($effective as $resolved) {
                $target = strlen($resolved['value']) <= 300 ? self::safeTarget($resolved['value']) : null;
                if ($target === null) {
                    $unknown = true;
                    continue;
                }
                $resolved['value'] = $target;
                $targets[] = ['kind' => 'url', 'variants' => [$resolved], 'unknown' => false];
            }
        }
        $targets = $this->combineUrls($targets)['variants'];
        $sole = !$unknown && count($targets) === 1 ? $targets[0] : null;
        $host = $sole && preg_match('~^https?://~i', $sole['value']);
        $certainty = $host ? 'definite' : (count($targets) > 1 || $unknown && $targets !== [] ? 'ambiguous' : 'unknown');
        $reasons = [];
        if ($certainty !== 'definite') {
            $reasons[] = $certainty === 'ambiguous' ? 'multiple_reachable_targets'
                : ($sole && $sole['config_key'] !== null ? 'runtime_config_origin' : 'unresolved_url_expression');
        }
        if (!$complete) {
            $reasons[] = 'unresolved_header_expression';
        }
        $segment = self::argument($node, $urlIndex);
        if ($segment instanceof Expr\BinaryOp\Concat && $segment->right instanceof Scalar\String_
            && str_starts_with($segment->right->value,'/')) $segment=$segment->left;
        $encoded = [];
        if ($segment instanceof Expr\BinaryOp\Concat && $segment->left instanceof Scalar\String_
            && str_ends_with($segment->left->value,'/') && $segment->right instanceof Expr\FuncCall
            && $segment->right->name instanceof Name && count($segment->right->args)===1
            && ($this->isFunction)($segment->right->name,'rawurlencode')) {
            $var=self::argument($segment->right,0);
            if ($var instanceof Expr\Variable && is_string($var->name) && strlen($var->name)<=128) {
                $guard=$locals['@guard:'.$var->name.'::nonblank_string'] ?? null;
                $encoded=['encoded_segment'=>self::location($segment->right,$var->name),
                    'segment_guard'=>$guard['anchors'][0] ?? null];
            }
        }
        return [...$encoded,'target' => $sole['value'] ?? null, 'origin_certainty' => $certainty,
            'alternatives' => $targets, 'header_sources' => (object) $headers, 'headers_complete' => $complete,
            'payload_sources' => (object) $payload,
            'payload_complete' => $payloadComplete,
            'payload_guards' => $guards,
            'uncertainty' => $reasons, 'config_key' => $sole['config_key'] ?? null, 'bearer' => $bearer];
    }
}

/** Only annotate AST nodes. Never evaluate PHP expressions or load application classes. */
final class ReceiverFacts
{
    private int $budget = 30000;
    private array $writes = [];
    private array $helpers = [];

    private static function field(?Expr $expr): ?string
    {
        return $expr instanceof Expr\PropertyFetch && $expr->var instanceof Expr\Variable
            && $expr->var->name === 'this' && $expr->name instanceof Node\Identifier
            && !isSensitiveKeyName($expr->name->name) ? $expr->name->name : null;
    }

    private function write(Expr $target, ?Expr $value = null): void
    {
        while ($target instanceof Expr\ArrayDimFetch) $target = $target->var;
        if ($target instanceof Expr\List_ || $target instanceof Expr\Array_) {
            foreach ($target->items as $item) if ($item) $this->write($item->value);
            return;
        }
        if (!$target instanceof Expr\PropertyFetch) return;
        $key = self::field($target) ?? ($target->name instanceof Node\Identifier ? $target->name->name : '*');
        if (isSensitiveKeyName($key)) return;
        $literal = $value instanceof Scalar\String_ && self::base($value->value)
            && !isset($this->writes[$key]) ? $value->value : null;
        $this->writes[$key] = ['line'=>$target->getStartLine(),'literal'=>$literal];
    }

    private static function base(string $url): bool
    {
        return strlen($url)<=240 && preg_match('~^https?://[a-z0-9.-]+(?::[0-9]+)?(?:/[a-z0-9._/-]*)?$~iD',$url)
            && redactSnippet($url)===$url;
    }

    private function walk(Node $node, int $depth = 0): void
    {
        if (--$this->budget<0 || $depth>100) { $this->budget=-1; return; }
        if ($node instanceof Expr\Assign || $node instanceof Expr\AssignRef || $node instanceof Expr\AssignOp
            || $node instanceof Expr\PreInc || $node instanceof Expr\PostInc
            || $node instanceof Expr\PreDec || $node instanceof Expr\PostDec) {
            $this->write($node->var,$node->getAttribute('constructor_literal'));
            if ($node instanceof Expr\AssignRef) $this->write($node->expr);
        }
        if ($node instanceof Stmt\Unset_) foreach ($node->vars as $v) $this->write($v);
        if ($node instanceof Stmt\Foreach_) $this->write($node->valueVar);
        foreach ($node->getSubNodeNames() as $key) {
            $v=$node->$key;
            if ($v instanceof Node) $this->walk($v,$depth+1);
            elseif (is_array($v)) foreach ($v as $part) if ($part instanceof Node) $this->walk($part,$depth+1);
        }
    }

    private function chain(Expr $v, int $depth=0): ?string
    {
        if ($depth>7) return null;
        if ($v instanceof Expr\Variable && $v->name==='this') return '$this';
        if ($v instanceof Expr\PropertyFetch && $v->name instanceof Node\Identifier && !isSensitiveKeyName($v->name->name)) {
            $head=$this->chain($v->var,$depth+1);
            return $head ? $head.'->'.$v->name->name : null;
        }
        if ($v instanceof Expr\ArrayDimFetch && $v->dim instanceof Scalar\String_
            && preg_match('/^\w{1,60}$/D',$v->dim->value) && !isSensitiveKeyName($v->dim->value)) {
            $head=$this->chain($v->var,$depth+1);
            return $head ? $head."['".$v->dim->value."']" : null;
        }
        return null;
    }

    private function parts(Expr $v, int $depth=0, array $bindings=[]): array
    {
        if ($depth>8 || --$this->budget<0) return [null];
        if ($v instanceof Expr\Variable && is_string($v->name)) return $bindings[$v->name] ?? [null];
        if ($v instanceof Expr\BinaryOp\Concat)
            return [...$this->parts($v->left,$depth+1,$bindings),...$this->parts($v->right,$depth+1,$bindings)];
        if ($v instanceof Scalar\InterpolatedString) {
            $parts=[];
            foreach ($v->parts as $item) {
                if ($item instanceof Node\InterpolatedStringPart) $parts[]=$item->value;
                else array_push($parts,...$this->parts($item,$depth+1,$bindings));
                if (count($parts)>16) return [null];
            }
            return $parts;
        }
        if ($v instanceof Scalar\String_) return [$v->value];
        if (($v instanceof Expr\MethodCall || $v instanceof Expr\StaticCall) && $v->name instanceof Node\Identifier
            && isset($this->helpers[$v->name->name])) {
            $h=$this->helpers[$v->name->name];
            if ($v instanceof Expr\StaticCall ? !($v->class instanceof Name && $v->class->toString()==='self' && $h->isStatic())
                : !($v->var instanceof Expr\Variable && $v->var->name==='this' && !$h->isStatic())) return [null];
            if (count($v->args)!==count($h->params) || count($v->args)>2) return [null];
            $args=[];
            foreach ($v->args as $i=>$arg) {
                if (!$arg instanceof Node\Arg || $arg->name || $arg->unpack || $h->params[$i]->variadic) return [null];
                $args[$h->params[$i]->var->name]=$this->parts($arg->value,$depth+1,$bindings);
            }
            return $this->parts($h->stmts[0]->expr,$depth+1,$args);
        }
        return [$this->chain($v) ? $v : null];
    }

    private function annotate(Expr $call, array $bindings): void
    {
        if (!$call instanceof Expr\MethodCall && !$call instanceof Expr\StaticCall) return;
        $arg=$call->args[0]??null;
        if (!$arg instanceof Node\Arg || $arg->name || $arg->unpack) return;
        $parts=$this->parts($arg->value,0,$bindings);
        $first=array_shift($parts);
        if (!$first instanceof Expr || !($key=self::field($first))) return;
        $suffix=''; $sources=[];
        foreach ($parts as $piece) {
            if (is_string($piece)) {
                if (strpbrk($piece,'?#')!==false) return;
                $suffix.=$piece;
            } elseif ($piece instanceof Expr && str_ends_with($suffix,'/') && ($src=$this->chain($piece)) && strlen($src)<200) {
                $suffix.='{dyn}'; $sources[]=$src;
            } else return;
        }
        if (strlen($suffix)>180 || !preg_match('~^/(?:[a-zA-Z0-9_.-]+|\{dyn\})(?:/(?:[a-zA-Z0-9_.-]+|\{dyn\}))*/?$~D',$suffix)
            || substr_count($suffix,'{dyn}')!==count($sources) || !preg_match('~^/[a-zA-Z0-9_-]~',$suffix)
            || preg_match('~/(?:\.|\.\.)(?:/|$)~',$suffix) || redactSnippet($suffix)!==$suffix) return;
        $call->setAttribute('receiver_url',['property'=>$key,'suffix'=>$suffix,'segments'=>$sources,'line'=>$first->getStartLine()]);
    }


    /** Only bind an immediate response guard to the exact preceding assignment. */
    private function guard(Expr $call, string $variable, ?Node $next): void
    {
        if (!$next instanceof Stmt\If_ || $next->elseifs || $next->else || count($next->stmts)!==1) return;
        $c=$next->cond;
        $method=null;
        if (($c instanceof Expr\BinaryOp\NotEqual || $c instanceof Expr\BinaryOp\NotIdentical)
            && $c->right instanceof Scalar\Int_ && $c->right->value>=100 && $c->right->value<=599) {
            $check=$c->left; $status=$c->right->value; $method='status';
        } elseif ($c instanceof Expr\BooleanNot) {
            $check=$c->expr; $status=200; $method='ok';
        } else return;
        if (!$check instanceof Expr\MethodCall || !$check->var instanceof Expr\Variable
            || $check->var->name!==$variable || !$check->name instanceof Node\Identifier
            || $check->name->name!==$method || $check->args) return;
        $stmt=$next->stmts[0];
        $info=['success_status'=>$status,'guard_line'=>$c->getStartLine()];
        if ($stmt instanceof Stmt\Return_ && $stmt->expr instanceof Expr\ConstFetch
            && strtolower($stmt->expr->name->toString())==='false') {
            $call->setAttribute('guard_info',$info+['failure'=>'return_false']);
            return;
        }
        if (!$stmt instanceof Stmt\Expression || !($v=$stmt->expr) instanceof Expr\MethodCall
            || !($v->var instanceof Expr\Variable && $v->var->name==='this') || !$v->name instanceof Node\Identifier
            || count($v->args)!==1 || !$v->args[0] instanceof Node\Arg || $v->args[0]->name || $v->args[0]->unpack
            || !$v->args[0]->value instanceof Expr\Variable || $v->args[0]->value->name!==$variable) return;
        $h=$this->errors[$v->name->name]??null;
        if ($h) $call->setAttribute('guard_info',$info+$h);
    }

    private array $errors=[];
    private function errorHelper(Stmt\ClassMethod $method): void
    {
        if (!$method->isPrivate() || $method->isStatic() || count($method->params)!==1
            || count($method->stmts??[])!==1) return;
        $stmt=$method->stmts[0];
        if (!$stmt instanceof Stmt\Expression || !$stmt->expr instanceof Expr\Throw_
            || !($new=$stmt->expr->expr) instanceof Expr\New_ || !$new->class instanceof Name) return;
        $fields=[];
        foreach ($new->args as $arg) {
            if (!$arg instanceof Node\Arg) continue;
            $field=$arg->value;
            if (!$field instanceof Expr\ArrayDimFetch || !$field->dim instanceof Scalar\String_
                || !in_array($field->dim->value,['message','code'],true)) continue;
            $json=$field->var;
            if ($json instanceof Expr\MethodCall && $json->var instanceof Expr\Variable
                && $json->var->name===$method->params[0]->var->name && $json->name instanceof Node\Identifier
                && $json->name->name==='json' && count($json->args)===1 && $json->args[0] instanceof Node\Arg
                && $json->args[0]->value instanceof Scalar\String_ && $json->args[0]->value->value==='error')
                $fields[]='error.'.$field->dim->value;
        }
        if ($fields) $this->errors[$method->name->name]=['failure'=>'throw','fields'=>$fields,
            'helper'=>$method->name->name,'throw_line'=>$stmt->getStartLine(),'exception'=>$new->class->toString()];
    }

    public static function mocks(Expr\StaticCall $call): array
    {
        $arg=$call->args[0]??null;
        if (!$arg instanceof Node\Arg || !$arg->value instanceof Expr\Array_) return [];
        $out=[];
        foreach ($arg->value->items as $item) {
            if (!$item || !$item->key instanceof Scalar\String_ || count($out)>=32) continue;
            $key=$item->key->value;
            if (strlen($key)>180 || !preg_match('~^(?:https?://)?[a-z0-9.-]+/[a-z0-9_./-]+$~iD',$key)
                || redactSnippet($key)!==$key) continue;
            $v=$item->value;
            if (!$v instanceof Expr\StaticCall || !$v->class instanceof Name || !$call->class instanceof Name
                || $v->class->toString()!==$call->class->toString() || !$v->name instanceof Node\Identifier
                || $v->name->name!=='response') continue;
            $code=$v->args[1]??null;
            if ($code instanceof Node\Arg && !$code->name && $code->value instanceof Scalar\Int_
                && $code->value->value>=100 && $code->value->value<=599)
                $out[]=['url'=>$key,'status'=>$code->value->value,'line'=>$item->getStartLine()];
        }
        return $out;
    }

    /** A typed selector is a possible dispatch route, never a runtime binding. */
    private function providerSelector(Stmt\ClassMethod $method): ?array
    {
        if (!$method->isPublic() || $method->isStatic() || $method->params
            || !$method->returnType instanceof Name || count($method->stmts??[]) !== 3) return null;
        [$lookup, $construct, $result] = $method->stmts;
        if (!$lookup instanceof Stmt\Expression || !$lookup->expr instanceof Expr\Assign
            || !$construct instanceof Stmt\Expression || !$construct->expr instanceof Expr\Assign
            || !$result instanceof Stmt\Return_ || !$result->expr instanceof Expr\Variable) return null;
        $config = $lookup->expr->expr;
        $new = $construct->expr->expr;
        if (!$config instanceof Expr\FuncCall || !$config->name instanceof Name
            || $config->name->toString() !== 'config' || count($config->args)!==1
            || !$config->args[0] instanceof Node\Arg || !$new instanceof Expr\New_
            || !$new->class instanceof Expr\Variable || !$lookup->expr->var instanceof Expr\Variable
            || !is_string($new->class->name) || $lookup->expr->var->name !== $new->class->name
            || !$construct->expr->var instanceof Expr\Variable || !is_string($result->expr->name)
            || $result->expr->name !== $construct->expr->var->name) return null;
        $key = $config->args[0]->value;
        if (!$key instanceof Expr\BinaryOp\Concat || !$key->left instanceof Expr\BinaryOp\Concat
            || !$key->left->left instanceof Scalar\String_ || !$key->right instanceof Scalar\String_
            || $key->right->value !== '.handler'
            || !preg_match('/^[\w.-]{1,120}\.$/D',$key->left->left->value)
            || !($field=self::field($key->left->right))) return null;
        return ['prefix'=>rtrim($key->left->left->value,'.'), 'property'=>$field, 'line'=>$config->getStartLine()];
    }

    /** Match make(X::id())->...->handler(X::class)->...->register() on one chain. */
    private function registration(Stmt\ClassMethod $method): void
    {
        if ($method->isStatic() || count($method->stmts??[]) !== 1) return;
        $stmt=$method->stmts[0];
        if (!$stmt instanceof Stmt\Expression || !$stmt->expr instanceof Expr\MethodCall
            || !$stmt->expr->name instanceof Node\Identifier || $stmt->expr->name->name!=='register') return;
        $call=$stmt->expr;
        $handler=null;
        for ($i=0; $i<24 && $call instanceof Expr\MethodCall; ++$i) {
            if (!$call->name instanceof Node\Identifier) return;
            if ($call->name->name==='name') return;
            if ($call->name->name==='handler') {
                if ($handler || count($call->args)!==1 || !$call->args[0] instanceof Node\Arg
                    || !$call->args[0]->value instanceof Expr\ClassConstFetch) return;
                $handler=$call;
            }
            $call=$call->var;
        }
        if (!$handler || !$call instanceof Expr\StaticCall || !$call->class instanceof Name
            || !$call->name instanceof Node\Identifier || $call->name->name!=='make'
            || count($call->args)!==1 || !$call->args[0] instanceof Node\Arg) return;
        $id=$call->args[0]->value;
        $target=$handler->args[0]->value->class;
        if ($id instanceof Expr\StaticCall && $id->name instanceof Node\Identifier
            && $id->name->name==='id' && !$id->args && $id->class instanceof Name && $target instanceof Name
            && $id->class::class===$target::class && $id->class->toString()===$target->toString())
            $handler->setAttribute('registration_builder',$call->class);
    }
    /** Recognize a literal ID and a simple constructor-backed Laravel map write.
     * Only a structural candidate: other boot hooks can still override the map.
     */
    private static function registryFacts(Stmt\ClassLike $node): array
    {
        $facts=[];
        $id=$node->getMethod('id');
        if ($id && $id->isStatic() && $id->isPublic() && !$id->params
            && count($id->stmts??[])===1 && $id->stmts[0] instanceof Stmt\Return_
            && ($key=$id->stmts[0]->expr) instanceof Scalar\String_
            && preg_match('/^[a-zA-Z][\w-]{0,63}$/D',$key->value)
            && redactSnippet($key->value)===$key->value)
            $facts['provider_id']=$key->value;

        $factory=$node->getMethod('make');
        $constructor=$node->getMethod('__construct');
        $setter=$node->getMethod('handler');
        $register=$node->getMethod('register');
        if (!$factory || !$factory->isPublic() || !$factory->isStatic()
            || !$constructor || $constructor->stmts || empty($constructor->params[0]->flags)
            || !$setter || !$setter->isPublic() || $setter->isStatic()
            || !$register || !$register->isPublic() || $register->isStatic()
            || count($register->stmts??[])!==3 || count($factory->stmts??[])!==1
            || count($setter->stmts??[])!==2) return $facts;

        // Compare canonical AST statements, never comments or raw source text.
        $print=new \PhpParser\PrettyPrinter\Standard();
        $param=$factory->params[0]->var->name??null;
        $field=$constructor->params[0]->var->name??null;
        $arg=$setter->params[0]->var->name??null;
        if (!is_string($param) || !is_string($arg) || !is_string($field)
            || $print->prettyPrint($factory->stmts)!=='return new self($'.$param.');'
            || $print->prettyPrint([$setter->stmts[0]])!=='$this->handler = $'.$arg.';'
            || $print->prettyPrint([$setter->stmts[1]])!=='return $this;') return $facts;
        foreach ($constructor->params as $p)
            if ($p->flags && $p->var->name==='handler') $promoted=true;
        if (empty($promoted)) return $facts;
        [$lookup,$put,$write]=$register->stmts;
        if (!$put instanceof Stmt\Expression || !$put->expr instanceof Expr\Assign
            || !$put->expr->var instanceof Expr\ArrayDimFetch
            || !$put->expr->var->var instanceof Expr\Variable
            || !is_string($var=$put->expr->var->var->name)
            || !$put->expr->var->dim || self::field($put->expr->var->dim)!==$field
            || !$put->expr->expr instanceof Expr\Array_) return $facts;
        $matches=0;
        foreach ($put->expr->expr->items as $entry) {
            if (!$entry || !$entry->key instanceof Scalar\String_ || $entry->unpack) return $facts;
            if ($entry->key->value==='handler') {
                if (self::field($entry->value)!=='handler') return $facts;
                ++$matches;
            }
        }
        if ($matches!==1 || !preg_match('~^\$(\w+) = config\(\'([\w.-]{1,120})\'\);$~D',
                $print->prettyPrint([$lookup]),$m) || $m[1]!==$var
            || $print->prettyPrint([$write])!=="config(['".$m[2]."' => $".$var."]);") return $facts;
        return $facts+['registry_prefix'=>$m[2],'registry_line'=>$write->getStartLine()];
    }

    /** Direct reads following the guard, stopping at control flow or reassignment. */
    private static function reads(Expr $call,string $variable,array $stmts,int $start): void
    {
        if (!($info=$call->getAttribute('guard_info'))) return;
        $reads=[];
        for ($i=$start;$i<$start+6 && isset($stmts[$i]);$i++) {
            $stmt=$stmts[$i];
            if (!$stmt instanceof Stmt\Expression && !$stmt instanceof Stmt\Return_) break;
            $expr=$stmt->expr;
            if ($expr instanceof Expr\Assign && $expr->var instanceof Expr\PropertyFetch) $expr=$expr->expr;
            elseif ($expr instanceof Expr\MethodCall && $expr->name instanceof Node\Identifier
                && $expr->name->name==='jsonUpdate' && ($expr->args[2]??null) instanceof Node\Arg)
                $expr=$expr->args[2]->value;
            elseif ($expr instanceof Expr\BinaryOp\Equal || $expr instanceof Expr\BinaryOp\Identical)
                $expr=$expr->left;
            $keys=[];
            while ($expr instanceof Expr\ArrayDimFetch && count($keys)<8
                && $expr->dim instanceof Scalar\String_ && preg_match('/^\w{1,48}$/D',$expr->dim->value)
                && !isSensitiveKeyName($expr->dim->value)) {
                array_unshift($keys,$expr->dim->value);
                $expr=$expr->var;
            }
            if (!$keys || !$expr instanceof Expr\MethodCall || !$expr->var instanceof Expr\Variable
                || $expr->var->name!==$variable || !$expr->name instanceof Node\Identifier
                || $expr->name->name!=='json' || $expr->args) break;
            $reads[]=implode('.',$keys).' at line '.$stmt->getStartLine();
            if ($stmt instanceof Stmt\Return_) break;
        }
        if ($reads) $call->setAttribute('guard_info',$info+['success_reads'=>$reads]);
    }

    public function inspect(Stmt\ClassLike $node): array
    {
        $defaults=[];
        foreach ($node->getProperties() as $prop) foreach ($prop->props as $member) {
            if (!$prop->isStatic() && !$prop->hooks && $member->default instanceof Scalar\String_
                && !isSensitiveKeyName($member->name->name) && self::base($member->default->value))
                $defaults[]=$member->name->name;
        }
        foreach ($node->getMethods() as $method) {
            $this->registration($method);
            $method->setAttribute('selector',$this->providerSelector($method));
            $this->errorHelper($method);
            if ($method->isPrivate() && count($method->stmts??[])===1 && $method->stmts[0] instanceof Stmt\Return_
                && $method->stmts[0]->expr) $this->helpers[$method->name->name]=$method;
            if (strtolower($method->name->name)==='__construct') {
                foreach ($method->params as $p) if ($p->flags) $this->writes[$p->var->name]=['line'=>$p->getStartLine(),'literal'=>null];
                $first=$method->stmts[0]??null;
                if ($first instanceof Stmt\Expression && $first->expr instanceof Expr\Assign && self::field($first->expr->var))
                    $first->expr->setAttribute('constructor_literal',$first->expr->expr);
            }
        }
        $this->walk($node);
        foreach ($node->getMethods() as $method) {
            if ($method->isStatic()) continue;
            $bindings=[];
            foreach ($method->stmts??[] as $pos=>$stmt) {
                if ($stmt instanceof Stmt\Return_ || $stmt instanceof Stmt\Expression) {
                    $expr=$stmt->expr;
                    if (!$expr) continue;
                    $value=$expr instanceof Expr\Assign ? $expr->expr : $expr;
                    $this->annotate($value,$bindings);
                    if ($value->hasAttribute('receiver_url') && $expr instanceof Expr\Assign
                        && $expr->var instanceof Expr\Variable && is_string($expr->var->name)) {
                        $this->guard($value,$expr->var->name,$method->stmts[$pos+1]??null);
                        self::reads($value,$expr->var->name,$method->stmts,$pos+2);
                    }
                    $next=[];
                    if ($expr instanceof Expr\Assign && $expr->var instanceof Expr\Variable && is_string($expr->var->name))
                        $next[$expr->var->name]=$this->parts($value,0,$bindings);
                    $bindings=$next;
                } else $bindings=[];
            }
        }
        return $this->budget<0 || count($this->writes)>256 ? [] : self::registryFacts($node)+['literal'=>$defaults,'writes'=>(object)$this->writes];
    }
}
