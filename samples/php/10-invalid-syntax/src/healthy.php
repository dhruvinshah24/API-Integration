<?php

declare(strict_types=1);

namespace App\Healthy;

final class StatusReporter
{
    public function report(): string
    {
        http_response_code(200);
        return json_encode(['ok' => true]);
    }
}
