<?php
namespace OperationEvidence\Case08;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $client = null) {
        return $this->send(); // @h1
    }
    private function send() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }

}
