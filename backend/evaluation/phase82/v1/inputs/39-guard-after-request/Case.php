<?php
namespace OperationEvidence\Case39;

use Illuminate\Support\Facades\Http;
final class Entry {
    public function run($flag = false, $items = [], $other = [], $client = null) {
        $result = Http::withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => $items]); // @s1
        if (empty($items)) { return null; } // @g1
        return $result;
    }
}
