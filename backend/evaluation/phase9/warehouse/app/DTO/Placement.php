<?php
namespace App\DTO;
final readonly class Placement {
    public function __construct(public string $reference, public string $warehouse,
        public string $bin, public int $quantity) {}
}
