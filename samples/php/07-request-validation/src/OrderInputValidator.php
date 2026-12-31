<?php

declare(strict_types=1);

namespace App\Validation;

final class OrderInputValidator
{
    public function validatePayload(): array
    {
        $raw = file_get_contents('php://input');
        $payload = json_decode($raw ?: '{}', true);

        if (empty($_POST['customer_id']) && !isset($payload['customer_id'])) {
            http_response_code(422);
            return ['error' => 'customer_id is required'];
        }
        if (!is_numeric($payload['amount_cents'] ?? null)) {
            http_response_code(422);
            return ['error' => 'amount_cents must be numeric'];
        }
        if (!filter_var($payload['email'] ?? '', FILTER_VALIDATE_EMAIL)) {
            http_response_code(422);
            return ['error' => 'valid email required'];
        }
        return $payload;
    }
}
