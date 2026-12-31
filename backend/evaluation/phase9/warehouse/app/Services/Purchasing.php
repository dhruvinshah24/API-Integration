<?php
namespace App\Services;
use App\Clients\Depot;
use App\DTO\Placement;
use App\Models\Purchase;
use App\Events\Placed;
final class Purchasing {
    public function __construct(private Depot $client) {}

    public function place(Placement $order) {
        $record = Purchase::where('reference', $order->reference)->firstOrFail();
        abort_unless($record->approved, 403);
        $reply = $this->client->submit($order->reference, $order->warehouse, $order->bin, $order->quantity);
        $record->state = 'placed';
        $record->save();
        event(new Placed($order->reference));
        return $reply->json();
    }

    public function fulfill(Purchase $order, int $units) {
        $response = $this->client->ship($order->reference, $units);
        $order->state = 'complete';
        $order->save();
        return $response;
    }

    public function cancel(Purchase $order) {
        abort_if($order->shipped > 0, 409);
        $order->state = 'cancelled';
        $order->save();
    }
}
