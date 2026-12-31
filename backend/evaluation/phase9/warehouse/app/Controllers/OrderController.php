<?php
namespace App\Controllers;
use App\DTO\Placement;
use App\Requests\OrderRequest;
use App\Services\Purchasing;
final class OrderController {
    public function store(OrderRequest $request, Purchasing $service) {
        $data = $request->validated();
        return $service->place(new Placement(...$data));
    }
}
