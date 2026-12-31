<?php
namespace Demo;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
Route::post('/v1/orders', [Checkout::class, 'send']); // INBOUND
class Checkout {
    public function send() { return ['accepted_locally' => true]; }
}
