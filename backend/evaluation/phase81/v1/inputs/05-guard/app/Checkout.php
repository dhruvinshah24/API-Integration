<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send(array $items) {
        if (empty($items)) { return null; }
        if (!is_int($items[0]['quantity'])) { throw new \InvalidArgumentException('quantity'); }
        return Http::post('https://basketpay.test/v1/orders', ['items'=>$items]); // OUTBOUND
    }
}
