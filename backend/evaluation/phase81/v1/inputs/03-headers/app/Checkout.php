<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body, $store, $key) {
        $headers = ['X-Stale' => 'obsolete'];
        $headers = ['X-Store-ID' => $store];
        $headers['Idempotency-Key'] = $key;
        return Http::withHeaders($headers)->post('https://basketpay.test/v1/orders', $body); // OUTBOUND
    }
}
