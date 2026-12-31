<?php
namespace OperationEvidence\Case27;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/returns', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
