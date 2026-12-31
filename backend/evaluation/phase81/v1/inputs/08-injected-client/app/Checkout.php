<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
class Checkout {
    public function __construct(private \Illuminate\Http\Client\Factory $http) {}
    public function send($body) {
        return $this->http->post('https://basketpay.test/v1/orders',$body); // OUTBOUND
    }
}
