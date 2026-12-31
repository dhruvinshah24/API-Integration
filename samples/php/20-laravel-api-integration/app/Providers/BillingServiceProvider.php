<?php

declare(strict_types=1);

namespace App\Providers;

use App\Contracts\BillingGatewayInterface;
use App\Services\StripeBillingGateway;
use Illuminate\Support\ServiceProvider;

final class BillingServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        $this->app->bind(BillingGatewayInterface::class, StripeBillingGateway::class);
    }
}
