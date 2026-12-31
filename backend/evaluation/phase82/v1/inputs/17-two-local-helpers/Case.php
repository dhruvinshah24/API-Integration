<?php
namespace OperationEvidence\Case17;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag) {
        if ($flag) { $helper = new Real(); } else { $helper = new Decoy(); }
        return $helper->submit(); // @h1
    }
}
final class Real {
    public function submit() {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
final class Decoy { public function submit() { return []; } }
