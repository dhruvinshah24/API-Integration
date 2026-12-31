<?php
final class DemoPayClient {
    public function send(string $customerId) {
        return \Illuminate\Support\Facades\Http::post(
            'https://api.demopay.test/v1/orders',
            ['customer_id' => $customerId]
        );
    }
}
