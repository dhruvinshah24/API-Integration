<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body) { return ['accepted_locally' => true]; }
    private function unused($body) {
        return Http::post('https://basketpay.test/v1/orders', $body); // OUTBOUND
    }
}
