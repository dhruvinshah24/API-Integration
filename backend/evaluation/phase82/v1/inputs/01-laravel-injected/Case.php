<?php
namespace OperationEvidence\Case01;

use Illuminate\Support\Facades\Http;
use Illuminate\Http\Client\{Factory};
final class Entry {
    public function __construct(private Factory $client) {}
    public function run() {
        return $this->client->withHeader('X-Store-ID', 'store')->post('https://orders.example.test/v2/orders', ['item' => ['sku' => 'sku-1', 'quantity' => 2]]); // @s1
    }
}
