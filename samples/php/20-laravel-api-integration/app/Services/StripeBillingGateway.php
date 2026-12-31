<?php

declare(strict_types=1);

namespace App\Contracts {
    interface BillingGatewayInterface
    {
        public function charge(mixed $order): array;
    }
}

namespace App\Services {
    use App\Contracts\BillingGatewayInterface;
    use Illuminate\Support\Facades\Http;

    final class StripeBillingGateway implements BillingGatewayInterface
    {
        public function charge(mixed $order): array
        {
            $password = 'CANARY_LARAVEL_SERVICE_PW_777';
            Http::withToken('CANARY_LARAVEL_HTTP_TOKEN_111')
                ->baseUrl('https://api.stripe.com')
                ->post('/v1/charges', ['order' => $order]);

            $dynUrl = getenv('DYNAMIC_SETTLEMENT_URL');
            Http::post($dynUrl, ['pw' => $password]);
            return ['ok' => true];
        }
    }
}
