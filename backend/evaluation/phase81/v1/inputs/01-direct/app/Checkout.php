<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function send($value) {
        return Http::withToken(config('services.basketpay.token'))
            ->withHeaders(['X-Store-ID' => 'store-demo'])
            ->post('https://basketpay.test/v1/orders', ['order_ref' => $value]); // OUTBOUND
    }
}
