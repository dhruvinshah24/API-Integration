<?php
namespace OperationEvidence\Case09;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $client = null) {
        if ($flag) {
            return 'preview';
        } else {
            return $this->other(); // @h1
        }
        return $this->send(); // @h2
    }
    private function send() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
    private function other() { return []; }
}
