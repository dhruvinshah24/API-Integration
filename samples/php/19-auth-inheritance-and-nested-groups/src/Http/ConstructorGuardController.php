<?php

declare(strict_types=1);

namespace App\Http;

final class ConstructorGuardController extends BaseAuthController
{
    public function __construct()
    {
        $provided = $_SERVER['HTTP_X_API_KEY'] ?? '';
        if (!hash_equals(getenv('ADMIN_API_KEY') ?: '', $provided)) {
            http_response_code(403);
            exit;
        }
    }

    public function auditLog(): string
    {
        http_response_code(200);
        return json_encode(['entries' => []], JSON_THROW_ON_ERROR);
    }
}
