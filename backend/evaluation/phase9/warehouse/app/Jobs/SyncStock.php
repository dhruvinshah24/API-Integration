<?php
namespace App\Jobs;
use App\Clients\Depot;
use App\Repositories\Inventory;
use Illuminate\Contracts\Queue\ShouldQueue;
final class SyncStock implements ShouldQueue {
    public function handle(Depot $client, Inventory $inventory) {
        $rows = $client->stock('east');
        $inventory->reconcile($rows);
    }
}
