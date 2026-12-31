<?php
namespace OperationEvidence\Case11;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $client = null) {
        return $this->forward(); // @h1
    }
    private function send() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
    private function forward() {
        return $this->send(); // @h2
    }
}
