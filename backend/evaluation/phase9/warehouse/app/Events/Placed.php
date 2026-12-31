<?php
namespace App\Events;
final readonly class Placed {
    public function __construct(public string $reference) {}
}
