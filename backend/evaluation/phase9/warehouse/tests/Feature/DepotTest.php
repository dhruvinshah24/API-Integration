<?php
namespace Tests\Feature;
use App\Clients\Depot;
use Illuminate\Support\Facades\Http;
use Tests\TestCase;
final class DepotTest extends TestCase {
    public function test_order_reference(): void {
        Http::fake(['https://depot.test/orders'=>Http::response(['id'=>'42'], 201)]);
        (new Depot('local'))->submit('A', 'east', 'B', 3);
        Http::assertSent(fn ($r) => $r->url() === 'https://depot.test/orders' && $r['reference'] === 'A');
    }

    public function test_stock_empty(): void {
        Http::fake(['https://depot.test/stock'=>Http::response(['items'=>[]])]);
        $this->assertSame([], (new Depot('local'))->stock('east'));
    }
}
