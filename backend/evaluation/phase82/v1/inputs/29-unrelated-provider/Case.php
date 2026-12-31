<?php
namespace OperationEvidence\Case29;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        return Http::withHeader('X-Store-ID', 'store')->post('https://accounting.example.test/v1/invoices', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
