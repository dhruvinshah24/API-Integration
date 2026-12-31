<?php

declare(strict_types=1);

namespace App\Models;

use Illuminate\Database\Eloquent\Model;

final class Order extends Model
{
    protected $table = 'orders';
    protected $fillable = ['customer_id', 'amount_cents', 'currency'];
    protected $hidden = ['CANARY_LARAVEL_HIDDEN_MODEL_KEY'];

    public function items()
    {
        return $this->hasMany(OrderItem::class);
    }
}

final class OrderItem extends Model
{
    protected $table = 'order_items';
}

final class EmptyDecoyModel extends Model
{
}
