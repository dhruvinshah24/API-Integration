<?php

declare(strict_types=1);

namespace App\Service;

use App\Client\PaymentGateway;

final class OrderService
{
    public function __construct(private PaymentGateway $gateway)
    {
    }

    public function createOrder(array $input): array
    {
        return $this->gateway->authorize($input);
    }
}
