<?php

declare(strict_types=1);

namespace App\Http\Controllers;

final class FakeController
{
    public function ping(): string
    {
        return 'ok';
    }
}

final class FakeEloquentModel
{
    protected $table = 'should_not_be_eloquent';
}
