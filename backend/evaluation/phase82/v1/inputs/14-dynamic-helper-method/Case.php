<?php
namespace OperationEvidence\Case14;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $client = null) {
        $method = 'send';
        return $this->$method(); // @h1
    }
    private function send() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }

}
