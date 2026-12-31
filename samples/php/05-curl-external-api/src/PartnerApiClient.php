<?php

declare(strict_types=1);

namespace App\Http;

final class PartnerApiClient
{
    public function submitPayment(array $payload): string|false
    {
        $ch = curl_init('https://api.partner-pay.example/v1/payments');
        curl_setopt($ch, CURLOPT_POST, true);
        curl_setopt($ch, CURLOPT_HTTPHEADER, ['Content-Type: application/json', 'Authorization: Bearer sk_test_51FAKE999EXAMPLE000']);
        curl_setopt($ch, CURLOPT_POSTFIELDS, json_encode($payload));
        curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
        return curl_exec($ch);
    }
}
