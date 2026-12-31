<?php

declare(strict_types=1);

namespace App\Security;

final class AdminGuardController
{
    public function handleAdminAction(): array
    {
        session_start();
        $headers = getallheaders();
        if (empty($_SESSION['user_id']) || ($_SESSION['role'] ?? '') !== 'admin') {
            http_response_code(403);
            exit;
        }

        $raw = file_get_contents('php://input');
        $payload = json_decode($raw ?: '{}', true);
        if (!isset($payload['order_id'], $payload['customer']['email'])) {
            http_response_code(422);
            return ['error' => 'missing fields'];
        }
        if (strlen((string) ($payload['reference'] ?? '')) < 3 || !ctype_digit((string) $payload['order_id'])) {
            http_response_code(422);
            return ['error' => 'invalid format'];
        }

        return ['ok' => true, 'headers_seen' => count($headers)];
    }
}
