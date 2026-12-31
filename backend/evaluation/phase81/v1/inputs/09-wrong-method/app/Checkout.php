<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body) {
        return Http::put('https://basketpay.test/v1/orders', $body); // OUTBOUND
    }
}
