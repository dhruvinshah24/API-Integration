<?php

declare(strict_types=1);

define('APP_SERVICE_NAME', 'acme-orders');
$gatewayUrl = getenv('PAYMENT_GATEWAY_URL');
$envMode = $_ENV['APP_ENV'] ?? 'production';

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$uri = $_SERVER['REQUEST_URI'] ?? '/';

if ($method === 'GET' && $uri === '/health') {
    http_response_code(200);
    header('Content-Type: application/json');
    echo json_encode(['status' => 'ok', 'service' => APP_SERVICE_NAME, 'mode' => $envMode]);
}
