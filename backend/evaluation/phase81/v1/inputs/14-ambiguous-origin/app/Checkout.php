<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body, bool $useBasketPay) {
        $url = 'https://other.test/v1/orders';
        if ($useBasketPay) { $url = 'https://basketpay.test/v1/orders'; }
        return Http::post($url, $body); // OUTBOUND
    }
}
