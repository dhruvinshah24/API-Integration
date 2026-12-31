<?php

declare(strict_types=1);

namespace App\Http;

abstract class BaseAuthController
{
    protected function requireBearer(): void
    {
        $header = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (!str_starts_with($header, 'Bearer ')) {
            http_response_code(401);
            exit;
        }
    }

    protected function respondError(int $code, string $message): string
    {
        http_response_code($code);
        return json_encode(['error' => $message], JSON_THROW_ON_ERROR);
    }
}
