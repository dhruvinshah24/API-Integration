<?php
namespace App\Clients;
use Illuminate\Support\Facades\Http;
final class Depot {
    public function __construct(private string $token) {}

    public function submit(string $ref, string $warehouse, string $bin, int $qty) {
        return Http::withToken($this->token)
            ->withHeaders(['X-Warehouse' => $warehouse])
            ->retry(3, 100)
            ->post('https://depot.test/orders', [
                'reference' => $ref,
                'location' => ['warehouse' => $warehouse],
                'quantity' => $qty,
            ]);
    }

    public function find(string $id) {
        return Http::withToken($this->token)->get('https://depot.test/orders/'.$id);
    }

    public function ship(string $ref, int $units) {
        return Http::withToken($this->token)->post('https://depot.test/shipments', [
            'reference' => $ref, 'units' => $units,
        ]);
    }

    public function stock(string $warehouse) {
        return Http::withToken($this->token)->withHeaders(['X-Warehouse' => $warehouse])
            ->get('https://depot.test/stock')->json('items');
    }

    public function supplier(string $id) {
        return Http::withToken($this->token)->get('https://depot.test/suppliers/'.rawurlencode($id));
    }

    public function onboard(string $name) {
        return Http::withToken($this->token)->post('https://depot.test/suppliers', ['name' => $name]);
    }
}
