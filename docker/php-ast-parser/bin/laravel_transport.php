<?php
declare(strict_types=1);

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Stmt;

/** Summarize only closed, type-checked request builders. Never execute user code. */
final class LaravelTransport
{
    private const FACTORY = 'illuminate\http\client\factory';
    private const PENDING = 'illuminate\http\client\pendingrequest';
    private int $budget = 24000;
    private array $helpers = [];
    private array $properties = [];

    public function __construct(private Closure $resolve, private Closure $isFunction) {}

    private function type(mixed $name): string
    {
        return $name instanceof Node\Name ? strtolower(($this->resolve)($name) ?? '') : '';
    }

    private function literalClass(mixed $arg): ?string
    {
        if (!$arg instanceof Node\Arg || $arg->unpack || $arg->name) return null;
        $v = $arg->value;
        return $v instanceof Expr\ClassConstFetch && $v->class instanceof Node\Name
            && $v->name instanceof Node\Identifier && strtolower($v->name->name)==='class'
            ? ($this->resolve)($v->class) : null;
    }

    private function container(Expr $node): ?string
    {
        return $node instanceof Expr\FuncCall && $node->name instanceof Node\Name
            && ($this->isFunction)($node->name, 'app') && count($node->args)===1
            ? $this->literalClass($node->args[0]) : null;
    }

    public static function attempts(array $args): ?int
    {
        $slots = [];
        $named = false;
        foreach ($args as $i=>$arg) {
            if (!$arg instanceof Node\Arg || $arg->unpack || $arg->byRef) return null;
            if ($arg->name) {
                $named = true;
                $key = $arg->name->name;
            } else {
                if ($named || $i>1) return null;
                $key = $i===0 ? 'times' : 'sleepMilliseconds';
            }
            if (isset($slots[$key])) return null;
            $v = $arg->value;
            if ($key==='throw') {
                if (!$v instanceof Expr\ConstFetch || !in_array(strtolower($v->name->toString()),['true','false'],true)) return null;
            } elseif (!in_array($key,['times','sleepMilliseconds'],true)
                || !$v instanceof Node\Scalar\Int_ || $v->value < ($key==='times' ? 1 : 0)) return null;
            $slots[$key] = $v;
        }
        return $slots['times']->value ?? null;
    }

    private function builder(Expr $expr, array $params): ?array
    {
        $retry = null;
        $steps = [];
        for ($i=0; $i<12; ++$i) {
            if ($expr instanceof Expr\PropertyFetch && $expr->var instanceof Expr\Variable
                && $expr->var->name==='this' && $expr->name instanceof Node\Identifier
                && isset($this->properties[$expr->name->name])) {
                $via = 'property';
            } elseif ($expr instanceof Expr\Variable && is_string($expr->name) && isset($params[$expr->name])) {
                $via = 'parameter';
            } elseif (strtolower($this->container($expr) ?? '')===self::FACTORY) {
                $via = 'container';
            } elseif (($expr instanceof Expr\MethodCall || $expr instanceof Expr\StaticCall)
                && $expr->name instanceof Node\Identifier && !$expr->isPartialFunctionApplication()) {
                $name = strtolower($expr->name->name);
                if ($name==='retry') {
                    if ($retry!==null || ($retry=self::attempts($expr->args))===null) return null;
                } elseif (in_array($name,['acceptjson','asjson'],true)) {
                    if ($expr->args) return null;
                } elseif (in_array($name,['timeout','connecttimeout'],true)) {
                    if (count($expr->args)!==1 || $expr->args[0]->unpack || $expr->args[0]->name) return null;
                    $v = $expr->args[0]->value;
                    if ($v instanceof Expr\Cast\Int_) $v=$v->expr;
                    if (!$v instanceof Node\Scalar\Int_ && !($v instanceof Expr\FuncCall
                        && $v->name instanceof Node\Name && ($this->isFunction)($v->name,'config')
                        && !$v->isPartialFunctionApplication())) return null;
                } else return null;
                $steps[]=$name;
                if ($expr instanceof Expr\MethodCall) {
                    $expr=$expr->var;
                    continue;
                }
                if ($this->type($expr->class)!=='illuminate\support\facades\http') return null;
                $via='facade';
            } else return null;
            return ['via'=>$via,'modifiers'=>array_reverse($steps),'attempts'=>$retry];
        }
        return null;
    }

    public function inspect(Stmt\Class_ $class, array $properties): void
    {
        foreach ($properties as $name=>$type) {
            if (strtolower($type)===self::FACTORY) $this->properties[$name]=true;
        }
        $methods=$class->getMethods();
        $counts=[];
        foreach ($methods as $m) {
            $key=strtolower($m->name->name);
            $counts[$key]=($counts[$key]??0)+1;
        }
        foreach ($methods as $m) {
            $key=strtolower($m->name->name);
            if ($counts[$key]!==1 || !$m->isPrivate() || $m->isStatic() || $m->params || $m->byRef
                || $this->type($m->returnType)!==self::PENDING || count($m->stmts??[])!==1
                || !$m->stmts[0] instanceof Stmt\Return_ || !$m->stmts[0]->expr) continue;
            $b=$this->builder($m->stmts[0]->expr,[]);
            if ($b && $b['modifiers'] && !isSensitiveKeyName($key)) {
                $this->helpers[$key]=$b+['helper'=>$m->name->name,'helper_line'=>$m->stmts[0]->getStartLine()];
            }
        }
        foreach ($methods as $m) {
            $params=[];
            foreach ($m->params as $p) {
                if (!$p->byRef && !$p->variadic && $this->type($p->type)===self::FACTORY
                    && $p->var instanceof Expr\Variable) $params[$p->var->name]=true;
            }
            $this->walk($m->stmts??[],$params,$m->isStatic(),null,0);
        }
    }

    private function walk(array $items, array &$params, bool $static, ?int $offset, int $depth): void
    {
        foreach ($items as $n) {
            if (--$this->budget<0 || $depth>64) return;
            if (!$n instanceof Node || $n instanceof Stmt\ClassLike || $n instanceof Stmt\Function_) continue;
            if ($n instanceof Expr\Variable && is_string($n->name)) unset($params[$n->name]);
            if ($n instanceof Expr\Closure || $n instanceof Expr\ArrowFunction) {
                $empty=[];
                $this->walk($n instanceof Expr\Closure ? $n->stmts : [$n->expr],$empty,$static||$n->static,$n->getStartFilePos(),$depth+1);
                continue;
            }
            if ($n instanceof Expr\MethodCall && $n->name instanceof Node\Identifier && !$n->isPartialFunctionApplication()) {
                $name=strtolower($n->name->name);
                if ($target=$this->container($n->var)) $n->setAttribute('app_receiver',$target);
                if (in_array($name,['bind','singleton','scoped','instance','needs'],true)
                    && ($contract=$this->literalClass($n->args[0]??null))) {
                    $app=$n->var instanceof Expr\PropertyFetch && $n->var->name instanceof Node\Identifier
                        && $n->var->name->name==='app' && $n->var->var instanceof Expr\Variable && $n->var->var->name==='this';
                    $n->setAttribute('registration',[$contract,$app && count($n->args)===2 && $name!=='instance'
                        ? $this->literalClass($n->args[1]) : null]);
                }
                if (in_array($name,['get','post','put','patch','delete','head'],true)) {
                    $v=$n->var;
                    $helper=!$static && $v instanceof Expr\MethodCall && !$v->args
                        && $v->var instanceof Expr\Variable && $v->var->name==='this' && $v->name instanceof Node\Identifier;
                    $proof=$helper ? ($this->helpers[strtolower($v->name->name)]??null) : $this->builder($v,$params);
                    if ($proof && !($static && $proof['via']==='property')) {
                        $n->setAttribute('transport_proof',$proof+['callback_offset'=>$offset]);
                        if ($helper || in_array($proof['via'],['parameter','container'],true)) {
                            $n->setAttribute('resolved_builder',true);
                        }
                    }
                }
            }
            foreach ($n->getSubNodeNames() as $key) {
                $v=$n->$key;
                $this->walk(is_array($v)?$v:[$v],$params,$static,$offset,$depth+1);
                if ($this->budget<0) return;
            }
        }
    }
}
