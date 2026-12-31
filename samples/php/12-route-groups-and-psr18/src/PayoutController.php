<?php

declare(strict_types=1);

namespace App\Http;

use GuzzleHttp\Client;
use Psr\Http\Client\ClientInterface;
use Psr\Http\Message\RequestFactoryInterface;

final class PayoutController
{
    public function __construct(
        private ClientInterface $psrClient,
        private RequestFactoryInterface $requestFactory,
    ) {
    }

    public function handleWebhook(): void
    {
        $req = $this->requestFactory->createRequest('POST', 'https://hooks.partner.example/v1/ack');
        $this->psrClient->sendRequest($req);

        $ch1 = curl_init();
        curl_setopt_array($ch1, [
            CURLOPT_URL => 'https://api.payouts.example/v1/notify',
            CURLOPT_POST => true,
        ]);
        curl_exec($ch1);

        $ch2 = curl_init('https://audit.payouts.example/v1/log');
        curl_exec($ch2);
    }

    public function listPayouts(): void
    {
        $guzzle = new Client(['base_uri' => 'https://api.stripe.com/v1']);
        $guzzle->post('/payouts', ['headers' => ['Authorization' => 'Bearer sk_test_51GUZZLE0001']]);
    }
}
