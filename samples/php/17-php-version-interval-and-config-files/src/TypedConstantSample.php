<?php

declare(strict_types=1);

namespace App\ConfigApp;

readonly class TypedConstantSample
{
    public function __construct(public string $gateway = 'demo-gateway')
    {
    }
}
