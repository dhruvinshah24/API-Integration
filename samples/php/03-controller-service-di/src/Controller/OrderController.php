<?php

declare(strict_types=1);

namespace App\Controller;

use App\Service\OrderService;

final class OrderController
{
    public function __construct(private readonly OrderService $orders)
    {
    }

    public function store(array $payload): string
    {
        $created = $this->orders->createOrder($payload);
        http_response_code(201);
        return json_encode($created);
    }
}
