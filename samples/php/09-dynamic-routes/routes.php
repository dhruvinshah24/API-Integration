<?php

declare(strict_types=1);

$prefix = '/api/' . ($version ?? 'v1');
$router->get($prefix . '/invoices', 'InvoiceController@index');

$uri = $_SERVER['REQUEST_URI'] ?? '/';
if (preg_match('#^/tenants/([a-z0-9]+)/status$#', $uri, $matches)) {
    http_response_code(200);
    echo json_encode(['tenant' => $matches[1]]);
}
