<?php

declare(strict_types=1);

namespace App\Decoys;

use PDO;

final class DecoyService
{
    public function processOrder(object $request, object $approvalService, object $redisClient, PDO $pdo): array
    {
        // Must NOT become an HTTP route
        $approval = $approvalService->get(42);
        // Must NOT become an outbound HTTP call
        $cached = $redisClient->get('order:42');
        // Must NOT become a dynamic SQL query
        $page = $request->query('page');

        $rows = [$approval, $cached, $page];
        // Must NOT become a request ValidationCapability
        if (empty($rows)) {
            return [];
        }

        // Custom HTTP header is NOT a ConfigReferenceCapability
        $traceId = $_SERVER['HTTP_X_TRACE_ID'] ?? '';
        // Passive header read in this method must NOT be promoted by unrelated hash_equals below
        $passiveAuth = $_SERVER['HTTP_AUTHORIZATION'] ?? '';

        return ['trace' => $traceId, 'has_auth' => $passiveAuth !== ''];
    }

    public function verifyWebhook(string $sig, string $expected): bool
    {
        return hash_equals($expected, $sig);
    }
}

final class StubController
{
    public function index(): ?array
    {
        return null;
    }
}
