<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($body) {
        return Http::post('https://basketpay.test/v1/orders', $body); // OUTBOUND
    }
    public function lookup() {
        return Http::withHeaders(['X-Store-ID'=>'store-demo'])->get('https://basketpay.test/v1/orders'); // OTHER_OUTBOUND
    }
}
