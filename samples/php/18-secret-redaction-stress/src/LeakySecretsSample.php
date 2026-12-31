<?php

declare(strict_types=1);

namespace App\Secrets;

final class LeakySecretsSample
{
    public function execute(string $payload, string $host, string $user): void
    {
        $sig = hash_hmac('sha256', $payload, 'CANARY_HMAC_SECRET_987654');
        $conn = mysqli_connect($host, $user, 'CANARY_MYSQLI_PASS_12345', 'orders');
        $ch = curl_init('https://api.secrets.example/v1/push');
        curl_setopt($ch, CURLOPT_USERPWD, 'svc_user:CANARY_CURL_PASS_555');
        curl_setopt_array($ch, [
            CURLOPT_HTTPHEADER => [
                'X-API-Key: CANARY_INLINE_API_KEY_777',
                'Authorization: Bearer sk_test_CANARY_BEARER_888',
            ],
        ]);
        curl_exec($ch);
    }
}
