<?php

declare(strict_types=1);

namespace App\Routing;

final class ChargeAction
{
    public function __invoke(): void
    {
        http_response_code(201);
        echo json_encode(['status' => 'charged']);
    }
}
