<?php
namespace OperationEvidence\Case13;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run() { return null; }
    private function send($n) {
        if ($n > 0) { return $this->send($n - 1); } // @h1
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
