<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body) {
        $baseUrl = config('services.basketpay.url');
        $endpoint = rtrim($baseUrl, '/') . '/v1/orders';
        return Http::post($endpoint, $body); // OUTBOUND
    }
}
