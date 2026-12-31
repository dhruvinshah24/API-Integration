<?php

declare(strict_types=1);

namespace App\Dto;

use Symfony\Component\Validator\Constraints as Assert;

final class CreateInvoiceDto
{
    #[Assert\NotBlank]
    #[Assert\Email]
    public string $customerEmail = '';

    #[Assert\Positive]
    public int $amountCents = 0;
}
