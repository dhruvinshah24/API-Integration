<?php

declare(strict_types=1);

namespace App\Contract {
    interface SettlementInterface
    {
        public function settle(int $amount): void;
    }
}

namespace App\Service {
    use App\Contract\SettlementInterface;
    use Symfony\Contracts\HttpClient\HttpClientInterface;

    final class BankSettlementService implements SettlementInterface
    {
        public function __construct(private readonly HttpClientInterface $client)
        {
        }

        public function settle(int $amount): void
        {
            $this->client->request('POST', 'https://api.bank.example/v2/settle', [
                'auth_bearer' => 'CANARY_SYMFONY_BEARER_333',
                'json' => ['amount' => $amount],
            ]);
            $dynamicUrl = getenv('DYNAMIC_BANK_URL');
            $this->client->request('GET', $dynamicUrl);
        }
    }
}
