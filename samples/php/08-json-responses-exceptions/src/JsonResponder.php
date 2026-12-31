<?php

declare(strict_types=1);

namespace App\Http;

use InvalidArgumentException;
use Throwable;

final class JsonResponder
{
    public function handle(callable $fn): void
    {
        try {
            $result = $fn();
            http_response_code(200);
            header('Content-Type: application/json');
            echo json_encode(['ok' => true, 'data' => $result]);
        } catch (InvalidArgumentException $e) {
            http_response_code(400);
            header('Content-Type: application/json');
            echo json_encode(['ok' => false, 'error' => $e->getMessage()]);
        } catch (Throwable $e) {
            http_response_code(500);
            echo json_encode(['ok' => false, 'error' => 'internal_error']);
        }
    }
}
