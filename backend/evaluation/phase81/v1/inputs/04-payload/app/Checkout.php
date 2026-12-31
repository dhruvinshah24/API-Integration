<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($ref, $items) {
        $payload = ['order_ref' => $ref, 'items' => array_map(function ($item) {
            return ['sku' => $item['sku'], 'quantity' => (int) $item['quantity']];
        }, $items)];
        return Http::post('https://basketpay.test/v1/orders', $payload); // OUTBOUND
    }
}
