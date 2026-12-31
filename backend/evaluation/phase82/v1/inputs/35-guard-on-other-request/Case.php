<?php
namespace OperationEvidence\Case35;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        if (empty($items)) { return null; } // @g1
        Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/returns', ['item' => $items]); // @s2
        return Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $other]); // @s1
    }
}
