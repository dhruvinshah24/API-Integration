<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body) {
        $client = new BasketPayClient();
        return $client->createOrder($body); // EDGE
    }
}
final class BasketPayClient {
    public function createOrder($body) {
        return Http::post('https://basketpay.test/v1/orders', $body); // OUTBOUND
    }
}
