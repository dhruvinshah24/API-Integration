<?php

declare(strict_types=1);

namespace App\Http\Requests;

use Illuminate\Foundation\Http\FormRequest;

final class StoreOrderRequest extends FormRequest
{
    public function authorize(): bool
    {
        return $this->user()->tokenCan('orders:write');
    }

    public function rules(): array
    {
        return [
            'customer_id' => 'required|uuid',
            'amount_cents' => ['required', 'integer', 'min:100'],
            'currency' => 'required|string|size:3',
        ];
    }
}
