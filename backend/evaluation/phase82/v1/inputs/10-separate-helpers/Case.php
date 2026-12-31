<?php
namespace OperationEvidence\Case10;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run() {
        $this->sendReturn(); // @h1
        return $this->send(); // @h2
    }
    private function sendReturn() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/returns', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s2
    }
    private function send() {
        return Http::post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
