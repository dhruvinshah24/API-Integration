<?php

declare(strict_types=1);

namespace App\Dynamic;

final class DynamicDispatcher
{
    public function dispatch(string $methodName, string $clsName, callable $cb, string $dynKey): mixed
    {
        $obj = new $clsName();
        $val = getenv($dynKey);
        call_user_func($cb, $val);
        return $this->$methodName($obj);
    }
}
