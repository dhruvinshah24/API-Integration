<?php

declare(strict_types=1);

use App\Controller\OrderController;

$router->get('/api/v1/orders', [OrderController::class, 'index']);
$router->post('/api/v1/orders', [OrderController::class, 'store']);
$app->delete('/api/v1/orders/{id}', [OrderController::class, 'destroy']);
