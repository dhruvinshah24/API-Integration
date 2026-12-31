<?php
namespace App\Requests;
use Illuminate\Foundation\Http\FormRequest;
final class OrderRequest extends FormRequest {
    public function rules(): array {
        return ['reference'=>'required|string', 'warehouse'=>'required|string',
            'bin'=>'required|string', 'quantity'=>'required|integer|min:1'];
    }
}
