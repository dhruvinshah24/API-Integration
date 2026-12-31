<?php
declare(strict_types=1);

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Stmt;
use PhpParser\NodeFinder;

/** Bounded structural proofs. A recorded call is possible, never guaranteed to commit. */
final class TransactionCallbacks
{
    private const DB = 'illuminate\support\facades\db';
    private int $budget = 4096;
    private array $relays = [];
    private array $edges = [];

    public function __construct(private Closure $resolve, private string $owner) {}

    // Calling a generator creates an iterator. It does not execute its body.
    // Fail closed even for nested generators and non-local transfers of control.
    private function deferred(array $stmts): bool
    {
        return (new NodeFinder())->findFirst($stmts, static fn(Node $n) =>
            $n instanceof Expr\Yield_ || $n instanceof Expr\YieldFrom
            || $n instanceof Stmt\Goto_ || $n instanceof Stmt\Label_
        ) !== null;
    }

    private function transaction(Expr $expr): Expr\Closure|Expr\ArrowFunction|null
    {
        if (!($expr instanceof Expr\StaticCall || $expr instanceof Expr\MethodCall)
            || !$expr->name instanceof Node\Identifier || strtolower($expr->name->name) !== 'transaction'
            || count($expr->args) < 1 || count($expr->args) > 2) {
            return null;
        }
        foreach ($expr->args as $arg) {
            if (!$arg instanceof Node\Arg || $arg->name || $arg->unpack || $arg->byRef) return null;
        }
        $db = $expr;
        if ($expr instanceof Expr\MethodCall) {
            $db = $expr->var;
            if (!$db instanceof Expr\StaticCall || !$db->name instanceof Node\Identifier
                || strtolower($db->name->name) !== 'connection' || $db->args !== []) return null;
        }
        if (!$db->class instanceof Node\Name || strtolower(($this->resolve)($db->class) ?? '') !== self::DB) return null;
        $cb = $expr->args[0]->value;
        return $cb instanceof Expr\Closure || $cb instanceof Expr\ArrowFunction ? $cb : null;
    }

    private function body(Expr\Closure|Expr\ArrowFunction $fn): array
    {
        return $fn instanceof Expr\Closure ? $fn->stmts : [new Stmt\Return_($fn->expr)];
    }

    private function outer(Node $stmt): ?Expr
    {
        if (!($stmt instanceof Stmt\Return_ || $stmt instanceof Stmt\Expression)) return null;
        $e = $stmt->expr;
        return $e instanceof Expr\Assign && $e->var instanceof Expr\Variable ? $e->expr : $e;
    }

    /** A private helper must forward its unmodified callable into one synchronous invocation. */
    private function relay(Stmt\ClassMethod $m): void
    {
        if (!$m->isPrivate() || $m->isStatic() || count($m->stmts ?? []) !== 1
            || $this->deferred($m->stmts)) return;
        $call = $this->outer($m->stmts[0]);
        if (!$call || !($fn = $this->transaction($call)) || !$fn instanceof Expr\Closure) return;
        $finder = new NodeFinder();
        if ($fn->params || ($fn->static && $finder->findFirst($fn->stmts,
            static fn(Node $n) => $n instanceof Expr\Variable && $n->name === 'this'))) return;
        $required = 0;
        foreach ($m->params as $i => $param) {
            if ($param->variadic || $param->byRef) return;
            if (!$param->default) $required = $i + 1;
        }
        foreach (array_slice($m->params,0,16) as $pos=>$p) {
            if (!$p->type instanceof Node\Identifier || strtolower($p->type->name) !== 'callable'
                || $p->byRef || $p->variadic || !$p->var instanceof Expr\Variable) continue;
            $name = $p->var->name;
            $uses = array_filter($fn->uses,fn($u)=>!$u->byRef && $u->var->name === $name);
            if (count($uses)!==1 || count($finder->find($m->stmts, fn(Node $n)=>
                $n instanceof Expr\Variable && (!is_string($n->name) || $n->name===$name)))!==2) continue;
            foreach ($fn->stmts as $stmt) {
                $e = $this->outer($stmt);
                if ($e instanceof Expr\FuncCall && $e->name instanceof Expr\Variable
                    && $e->name->name===$name && !$e->args) {
                    $this->relays[strtolower($m->name->name)] = [
                        $pos,$call,$fn,$e,$m->name->name,$name,$required,count($m->params)
                    ];
                    break;
                }
                if ($stmt instanceof Stmt\Return_ || $e instanceof Expr\Throw_) break;
                if ($stmt instanceof Stmt\If_ && (!$stmt->else && !$stmt->elseifs
                    && count($stmt->stmts)===1 && $stmt->stmts[0] instanceof Stmt\Return_)) continue;
                if (!$stmt instanceof Stmt\Expression || $e instanceof Expr\Include_
                    || $e instanceof Expr\Eval_ || $e instanceof Expr\Exit_) break;
            }
        }
    }

    public function analyse(Stmt\Class_ $class): array
    {
        $methods = $class->getMethods();
        if ($class->isFinal()) foreach ($methods as $m) $this->relay($m);
        foreach ($methods as $m) {
            if (!$m->stmts || $this->budget<=0 || $this->deferred($m->stmts)) continue;
            $origins = [];
            foreach ($m->params as $p) {
                if ($p->var instanceof Expr\Variable && is_string($p->var->name))
                    $origins[$p->var->name] = ['origin'=>'parameter','line'=>$p->getStartLine(),'inputs'=>[]];
            }
            $this->walk($m->stmts,$this->owner.'::'.$m->name->name,$origins,!$m->isStatic(),0);
        }
        return $this->edges;
    }

    private function variables(Node $node): array
    {
        $names = [];
        foreach ((new NodeFinder())->findInstanceOf([$node],Expr\Variable::class) as $v) {
            if (is_string($v->name) && $v->name!=='this') $names[$v->name]=true;
            if (count($names)>=32) break;
        }
        return array_keys($names);
    }

    private function walk(array $stmts,string $owner,array $origins,bool $thisBound,int $depth): void
    {
        if ($depth>=6) return;
        foreach ($stmts as $stmt) {
            if (--$this->budget<0 || count($this->edges)>=96) return;
            if ($stmt instanceof Stmt\TryCatch) {
                $this->walk($stmt->stmts,$owner,$origins,$thisBound,$depth+1);
                return;
            }
            $call = $this->outer($stmt);
            if (!$call) {
                if ($stmt instanceof Stmt\If_ && !$stmt->else && !$stmt->elseifs
                    && count($stmt->stmts)===1 && $stmt->stmts[0] instanceof Stmt\Return_) continue;
                return;
            }
            $fn=$this->transaction($call);
            $relay=null;
            if (!$fn && $thisBound && $call instanceof Expr\MethodCall && $call->var instanceof Expr\Variable
                && $call->var->name==='this' && $call->name instanceof Node\Identifier
                && ($relay=$this->relays[strtolower($call->name->name)] ?? null)
                && count($call->args)>=$relay[6] && count($call->args)<=$relay[7]
                && !array_filter($call->args,fn($a)=>!$a instanceof Node\Arg || $a->name || $a->unpack || $a->byRef)) {
                $candidate=$call->args[$relay[0]]->value ?? null;
                if (($candidate instanceof Expr\Closure || $candidate instanceof Expr\ArrowFunction)
                    && !$candidate->params) $fn=$candidate;
            }
            if ($fn) {
                $this->link($fn,$call,$owner,$origins,$thisBound,$depth,$relay,$stmt instanceof Stmt\Return_);
            }
            if ($stmt instanceof Stmt\Return_ || $call instanceof Expr\Throw_
                || $call instanceof Expr\Exit_ || $call instanceof Expr\AssignRef) return;
            if ($stmt->expr instanceof Expr\Assign && $stmt->expr->var instanceof Expr\Variable
                && is_string($stmt->expr->var->name)) {
                $origins[$stmt->expr->var->name]=['origin'=>'assignment','line'=>$stmt->getStartLine(),
                    'inputs'=>$this->variables($call)];
            } else {
                // Unknown side effects must not propagate an earlier assignment as a definite value.
                $origins=[];
            }
        }
    }

    private function link(Expr $fn,Expr $call,string $owner,array $origins,bool $thisBound,
                          int $depth,?array $relay,bool $returned): void
    {
        $body=$this->body($fn);
        if (count($fn->params)>1 || ($fn->params && ($fn->params[0]->byRef
            || $fn->params[0]->variadic || $fn->params[0]->type))) return;
        $finder=new NodeFinder();
        $bound=$thisBound && !$fn->static;
        if ((!$bound && $finder->findFirst($body,fn($n)=>$n instanceof Expr\Variable && $n->name==='this'))
            || $this->deferred($body)) return;
        $names=[];
        if ($fn instanceof Expr\Closure) {
            foreach ($fn->uses as $u) {
                if (is_string($u->var->name)) $names[$u->var->name]=$u->byRef?'reference':'value';
            }
        } else {
            $names=array_fill_keys($this->variables($fn->expr),'implicit');
            foreach ($fn->params as $p) unset($names[$p->var->name]);
        }
        if (count($names)>32 || strlen($owner)>400) return;
        $captures=[];
        $nested=[];
        foreach ($names as $name=>$mode) {
            $origin=$origins[$name] ?? ['origin'=>'unknown','line'=>null,'inputs'=>[]];
            $captures[]=['name'=>$name,'mode'=>$mode]+$origin;
            $nested[$name]=$origin;
        }
        $symbol=$owner.'@tx'.$fn->getStartFilePos();
        $arguments=[];
        foreach ($body as $statement) {
            $inner=$this->outer($statement);
            if ($inner instanceof Expr\MethodCall && $inner->name instanceof Node\Identifier) {
                foreach (array_slice($inner->args,0,16) as $index=>$arg) {
                    if (!$arg instanceof Node\Arg || $arg->name || $arg->unpack || $arg->byRef) break;
                    $value=$arg->value;
                    if (!($value instanceof Expr\Variable || $value instanceof Expr\PropertyFetch
                        || $value instanceof Expr\ArrayDimFetch)) continue;
                    $path=formatExprSummary($value);
                    if (strlen($path)<=160 && preg_match('/^\$\w+(?:(?:->\w+)|(?:\[\x27\w+\x27\]))*$/D',$path)) {
                        $arguments[]=['line'=>$inner->getStartLine(),'method'=>$inner->name->name,
                            'position'=>$index,'expression'=>$path];
                    }
                }
            }
            if (count($arguments)>=16 || $statement instanceof Stmt\Return_) break;
        }
        $fn->setAttribute('transaction_symbol',$symbol);
        $tx=$relay[1] ?? $call;
        $invoke=$relay[3] ?? $tx;
        $this->edges[]=[
            'source'=>$owner,'target'=>$symbol,'kind'=>$fn instanceof Expr\Closure?'closure':'arrow',
            'captures'=>$captures,'this_bound'=>$bound,'returned'=>$returned,
            'arguments'=>array_slice($arguments,0,16),
            'definition'=>[$fn->getStartLine(),$fn->getEndLine()],
            'transaction'=>[$tx->getStartLine(),$tx->getEndLine()],
            'invocation'=>[$invoke->getStartLine(),$invoke->getEndLine()],
            'helper'=>$relay ? $this->owner.'::'.$relay[4] : null,
            'parameter'=>$relay[5] ?? null,
            'connection'=>$tx instanceof Expr\MethodCall,
        ];
        $this->walk($body,$symbol,$nested,$bound,$depth+1);
    }
}
