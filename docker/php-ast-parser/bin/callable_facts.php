<?php
declare(strict_types=1);

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Stmt;

/**
 * Lexical facts only. A callback argument is NOT an invocation.
 * Bind across files after assembly of the complete snapshot.
 */
final class CallableFacts
{
    private array $returns = [];
    private int $remaining = 16000;
    public bool $limited = false;

    public function __construct(
        private Closure $resolve,
        private Closure $isFunction,
        private string $owner,
    ) {}

    /** Never cross lexical boundaries while looking for a call to a formal. */
    private function nodes(array $items, bool $nested = false, int $depth = 0): Generator
    {
        foreach ($items as $node) {
            if (!$node instanceof Node) continue;
            if (--$this->remaining < 0 || $depth > 64) {
                $this->limited = true;
                return;
            }
            yield $node;
            if (!$nested && ($node instanceof Node\FunctionLike || $node instanceof Stmt\ClassLike)) continue;
            foreach ($node->getSubNodeNames() as $key) {
                $value = $node->$key;
                yield from $this->nodes(is_array($value) ? $value : [$value], $nested, $depth + 1);
                if ($this->limited) return;
            }
        }
    }

    private function receiver(Expr $v, bool $static): ?array
    {
        if (!$static && $v instanceof Expr\Variable && $v->name === 'this') {
            return [$this->owner, 'this'];
        }
        if ($v instanceof Expr\New_ && $v->class instanceof Node\Name && !$v->args) {
            return [($this->resolve)($v->class), 'new'];
        }
        if ($v instanceof Expr\FuncCall && $v->name instanceof Node\Name
            && ($this->isFunction)($v->name, 'app') && count($v->args) === 1
            && $v->args[0] instanceof Node\Arg && !$v->args[0]->unpack && !$v->args[0]->name
            && ($arg = $v->args[0]->value) instanceof Expr\ClassConstFetch
            && $arg->name instanceof Node\Identifier && strtolower($arg->name->name) === 'class'
            && $arg->class instanceof Node\Name) {
            return [($this->resolve)($arg->class), 'container'];
        }
        return null;
    }

    private function literal(Expr $v, bool $static, array $origins): ?array
    {
        $at = ['offset'=>$v->getStartFilePos(), 'creation'=>$v->getStartLine()];
        if ($v instanceof Expr\ArrowFunction || $v instanceof Expr\Closure) {
            $arrow = $v instanceof Expr\ArrowFunction;
            $names = [];
            $bound = [];
            foreach ($v->params as $p) {
                if (!$p->default && !$p->variadic) return null;
                $bound[$p->var->name] = true;
            }
            if (!$arrow) {
                foreach ($v->uses as $use) {
                    $names[$use->var->name] = $use->byRef ? 'reference' : 'value';
                }
            }
            $usesThis = false;
            foreach ($this->nodes($arrow ? [$v->expr] : $v->stmts) as $n) {
                if ($n instanceof Expr\Yield_ || $n instanceof Expr\YieldFrom
                    || $n instanceof Node\FunctionLike || $n instanceof Stmt\ClassLike) return null;
                if (!$n instanceof Expr\Variable) continue;
                if (!is_string($n->name)) return null;
                if ($n->name === 'this') {
                    if ($v->static || $static) return null;
                    $usesThis = true;
                } elseif ($arrow && !isset($bound[$n->name])) {
                    $names[$n->name] = 'implicit';
                }
            }
            if (count($names)>32) return null;
            $captures = [];
            foreach ($names as $name=>$mode) {
                if (isSensitiveKeyName($name)) return null;
                [$origin,$line] = $mode === 'reference' ? ['unknown',null]
                    : ($origins[$name] ?? ['unknown',null]);
                $captures[] = compact('name','mode','origin','line') + ['inputs'=>[]];
            }
            return $at + ['kind'=>$arrow?'arrow':'closure','captures'=>$captures,'this_bound'=>$usesThis];
        }

        $kind = 'first_class';
        $target = null;
        $method = null;
        $dispatch = 'instance';
        if ($v instanceof Expr\Array_ && count($v->items)===2) {
            foreach ($v->items as $item) {
                if (!$item || $item->unpack || $item->key || $item->byRef) return null;
            }
            [$a,$b] = [$v->items[0]->value,$v->items[1]->value];
            if (!$b instanceof Node\Scalar\String_ || !preg_match('/^[a-z_]\w{0,100}$/iD',$b->value)) return null;
            $method = $b->value;
            $kind = 'array';
            if ($a instanceof Expr\ClassConstFetch && $a->class instanceof Node\Name
                && $a->name instanceof Node\Identifier && strtolower($a->name->name)==='class') {
                $target = ($this->resolve)($a->class);
                $dispatch = 'static';
            } elseif (!$static && $a instanceof Expr\Variable && $a->name==='this') {
                $target = $this->owner;
            }
        } elseif (($v instanceof Expr\StaticCall || $v instanceof Expr\MethodCall)
            && $v->isPartialFunctionApplication() && count($v->args)===1 && $v->args[0] instanceof Node\VariadicPlaceholder && $v->name instanceof Node\Identifier) {
            $method = $v->name->name;
            if ($v instanceof Expr\StaticCall && $v->class instanceof Node\Name) {
                $target = ($this->resolve)($v->class);
                $dispatch = 'static';
            } elseif ($v instanceof Expr\MethodCall && !$static
                && $v->var instanceof Expr\Variable && $v->var->name==='this') {
                $target = $this->owner;
            }
        } elseif ($v instanceof Expr\New_ && $v->class instanceof Node\Name && !$v->args) {
            $kind = 'invokable';
            $target = ($this->resolve)($v->class);
            $method = '__invoke';
        }
        return $target && $method && !isSensitiveKeyName($method)
            ? $at + compact('kind','target','method','dispatch') : null;
    }

    /** Only direct statement calls on a possible path. No loops or delayed bodies. */
    private function statements(array $stmts, array $origins, array $values, bool $static, array $guards = []): Generator
    {
        foreach ($stmts as $stmt) {
            if ($this->limited) return;
            if ($stmt instanceof Stmt\TryCatch || $stmt instanceof Stmt\If_) {
                if ($stmt instanceof Stmt\If_) {
                    foreach ($this->nodes([$stmt->cond]) as $read) {
                        if ($read instanceof Expr\Variable && is_string($read->name)) {
                            unset($values[$read->name],$origins[$read->name]);
                        }
                    }
                }
                yield from $this->statements($stmt->stmts, $origins, $values, $static, [...$guards,$stmt->getStartLine()]);
                $values = $origins = [];
                continue;
            }
            if (!$stmt instanceof Stmt\Expression && !$stmt instanceof Stmt\Return_) {
                $values = $origins = [];
                continue;
            }
            $expr = $stmt->expr;
            $site = ['guards'=>$guards,'return_line'=>$stmt instanceof Stmt\Return_ ? $stmt->getStartLine() : null];
            $assign = $expr instanceof Expr\Assign && $expr->var instanceof Expr\Variable
                && is_string($expr->var->name) ? $expr->var->name : null;
            if ($assign !== null) {
                $expr = $expr->expr;
                // A lexical return reference, not proof that the value is unchanged.
                foreach ($this->returns as $later) {
                    if ($later->getStartFilePos() <= $stmt->getStartFilePos()) continue;
                    if ($later instanceof Stmt\Return_ && $later->expr instanceof Expr\Variable
                        && $later->expr->name === $assign) {
                        $site['return_reference'] = $later->getStartLine();
                        break;
                    }
                }
            }
            if ($expr instanceof Expr\FuncCall && $expr->name instanceof Expr\Variable
                && is_string($expr->name->name) && !$expr->args) {
                $name = $expr->name->name;
                if (!isSensitiveKeyName($name)) {
                    yield $site + ['formal'=>$name,'line'=>$expr->getStartLine(),'value'=>$values[$name] ?? null];
                }
            }
            if ($expr instanceof Expr\MethodCall &&  $expr->name instanceof Node\Identifier
                && ($receiver=$this->receiver($expr->var,$static)) && $receiver[0]
                && count($expr->args)<=16 && !isSensitiveKeyName($expr->name->name)) {
                $args = [];
                $literals = [];
                foreach ($expr->args as $pos=>$arg) {
                    if (!$arg instanceof Node\Arg || $arg->byRef || $arg->unpack
                        || ($arg->name && isSensitiveKeyName($arg->name->name))) {
                        $literals = [];
                        break;
                    }
                    $args[] = $arg->name?->name;
                    $v = $arg->value;
                    $cb = $v instanceof Expr\Variable && is_string($v->name)
                        ? ($values[$v->name] ?? null) : $this->literal($v,$static,$origins);
                    if ($cb) $literals[$pos] = $cb;
                }
                foreach ($literals as $pos=>$cb) {
                    yield $site + ['line'=>$expr->getStartLine(),'end'=>$expr->getEndLine(),'receiver'=>$receiver[0],'via'=>$receiver[1],
                        'member'=>$expr->name->name,'arguments'=>$args,'position'=>$pos,'value'=>$cb];
                }
            }
            if ($stmt instanceof Stmt\Return_ || $expr instanceof Expr\Throw_
                || $expr instanceof Expr\Exit_) return;
            if ($assign !== null) {
                $cb = $this->literal($expr,$static,$origins);
                unset($values[$assign]);
                if ($cb) $values[$assign] = $cb;
                foreach ($this->nodes([$expr]) as $part) {
                    if ($part instanceof Expr\Variable && is_string($part->name)) {
                        unset($values[$part->name], $origins[$part->name]);
                    }
                }
                $origins[$assign] = ['assignment',$stmt->getStartLine()];
            } else {
                $origins = $values = [];
            }
        }
    }

    public function analyse(Stmt\Class_ $class): Generator
    {
        foreach ($class->getMethods() as $m) {
            if ($this->limited) return;
            if (!$m->stmts || count($m->params)>32) continue;
            $this->returns = [];
            $throws = [];
            $params = $origins = $uses = [];
            foreach ($m->params as $p) {
                if ($p->byRef || $p->variadic || !$p->var instanceof Expr\Variable) continue 2;
                $name = $p->var->name;
                $params[] = isSensitiveKeyName($name) ? null : $name;
                $origins[$name] = ['parameter',$p->getStartLine()];
            }
            foreach ($this->nodes($m->stmts) as $n) {
                if ($n instanceof Expr\Throw_ && count($throws)<32) $throws[]=$n->getStartLine();
                if ($n instanceof Stmt\Return_ && count($this->returns)<32) $this->returns[] = $n;
                if ($n instanceof Expr\Yield_ || $n instanceof Expr\YieldFrom
                    || $n instanceof Stmt\Goto_ || $n instanceof Stmt\Label_
                    || $n instanceof Expr\AssignRef || $n instanceof Stmt\Global_
                    || $n instanceof Expr\Eval_ || $n instanceof Expr\Include_) continue 2;
                if ($n instanceof Expr\Closure) {
                    foreach ($n->uses as $use) {
                        if ($use->byRef) $uses[$use->var->name] = 1000;
                    }
                }
                if ($n instanceof Expr\Variable) {
                    if (!is_string($n->name)) continue 2;
                    $uses[$n->name] = ($uses[$n->name] ?? 0)+1;
                }
            }
            $pending = [];
            foreach ($this->statements($m->stmts,$origins,[],$m->isStatic()) as $fact) {
                if (isset($fact['formal']) && !$fact['value']) {
                    $i = array_search($fact['formal'],$params,true);
                    if ($i===false) continue;
                    $type = $m->params[$i]->type;
                    if (!(($type instanceof Node\Identifier && strtolower($type->name)==='callable')
                        || ($type instanceof Node\Name && strtolower((string) ($this->resolve)($type))==='closure'))) continue;
                    $fact['references'] = $uses[$fact['formal']];
                    $early = array_map(fn($r)=>$r->getStartLine(), $this->returns);
                    $fact['exit_lines'] = array_values(array_filter([...$early,...$throws],
                        fn($line)=>$line<$fact['line']));
                    $fact['exit_lines'] = array_slice($fact['exit_lines'],0,32);
                    $fact['throw_lines'] = array_values(array_filter($throws,fn($line)=>$line>$fact['line']));
                    $fact['arguments'] = $params;
                    $fact['position'] = $i;
                }
                $pending[] = ['owner'=>$this->owner,'caller'=>$m->name->name]+$fact;
                if (count($pending)>64) {
                    $this->limited = true;
                    return;
                }
            }
            if ($this->limited) return;
            foreach ($pending as $site) {
                if (isset($site['references'])) {
                    $calls = array_filter($pending, fn($x)=>isset($x['references']) && $x['formal']===$site['formal']);
                    if (count($calls)!==$site['references']) continue;
                }
                yield $site;
            }
        }
    }
}
