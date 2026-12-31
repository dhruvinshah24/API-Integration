<?php

declare(strict_types=1);

namespace App\Http\Controllers;

use App\Contracts\BillingGatewayInterface;
use App\Http\Requests\StoreOrderRequest;
use App\Models\Order;
use Illuminate\Routing\Controller;

final class OrderController extends Controller
{
    public function __construct(private readonly BillingGatewayInterface $gateway)
    {
        $this->middleware('can:manage-orders')->only(['destroy']);
    }

    public function index()
    {
        return response()->json(['items' => Order::all()], 200);
    }

    public function store(StoreOrderRequest $request)
    {
        $order = Order::create([
            'customer_id' => $request->input('customer_id'),
            'amount_cents' => $request->input('amount_cents'),
        ]);
        $this->gateway->charge($order);
        return response()->json(['id' => 1], 201);
    }

    public function show(string $id)
    {
        return response()->json(['item' => Order::findOrFail($id)], 200);
    }

    public function destroy(string $id)
    {
        $this->authorize('delete', $id);
        Order::destroy($id);
        return response()->json(['deleted' => true], 200);
    }
}
