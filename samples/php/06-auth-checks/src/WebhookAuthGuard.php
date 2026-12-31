<?php

declare(strict_types=1);

namespace App\Security;

use RuntimeException;

final class WebhookAuthGuard
{
    public function verifyRequest(string $rawBody): void
    {
        $authHeader = $_SERVER['HTTP_AUTHORIZATION'] ?? '';
        if (!str_starts_with($authHeader, 'Bearer ')) {
            http_response_code(401);
            throw new RuntimeException('Missing Bearer token');
        }

        $signature = $_SERVER['HTTP_X_SIGNATURE'] ?? '';
        $secret = getenv('WEBHOOK_SIGNING_SECRET') ?: '';
        $expected = hash_hmac('sha256', $rawBody, $secret);
        if (!hash_equals($expected, $signature)) {
            http_response_code(403);
            throw new RuntimeException('Invalid signature');
        }
    }
}
