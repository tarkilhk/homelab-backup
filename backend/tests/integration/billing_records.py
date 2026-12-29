"""Trusted billing fixture and external readback oracle for the isolated M2 lab."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from decimal import Decimal

Run = Callable[[str], bytes]


def _cut(revision: int) -> tuple[str, str]:
    if type(revision) is not int or revision not in (1, 2):
        raise ValueError("Expected billing revision 1 or 2")
    return ("A", "123.25") if revision == 1 else ("B", "487.75")


def attachment(revision: int) -> bytes:
    # Equal lengths make a size-only delta or verification fail the drill.
    label, total = _cut(revision)
    return f"Lab Freight delivery note HB-2026-001\nRevision {label} / SGD {total}\n".encode()


_BOOT = r"""<?php
use App\Factory\ClientFactory;
use App\Factory\InvoiceFactory;
use App\Factory\InvoiceItemFactory;
use App\Jobs\Util\UploadFile;
use App\Models\Company;
use App\Models\Currency;
use App\Models\Invoice;
use Illuminate\Http\UploadedFile;
use Illuminate\Support\Facades\Crypt;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Storage;

try {
    chdir('/var/www/app');
    require 'vendor/autoload.php';
    $app = require 'bootstrap/app.php';
    $app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
    $company = Company::query()->sole();
    $owner = $company->owner();
    if (!$owner || config('filesystems.disks.local.driver') !== 'local') {
        throw new RuntimeException();
    }
"""

_SEED = r"""
    DB::beginTransaction();
    if ($revision === 'A') {
        $client = ClientFactory::create($company->id, $owner->id);
        $client->name = 'Lab Freight';
        $settings = $client->settings;
        $settings->currency_id = (string) Currency::where('code', 'SGD')->sole()->id;
        $client->settings = $settings;
        $client->saveQuietly();
        $invoice = InvoiceFactory::create($company->id, $owner->id);
        $invoice->client()->associate($client);
        $invoice->number = 'HB-2026-001';
    } else {
        $invoice = Invoice::where('number', 'HB-2026-001')->sole();
        if (Crypt::decryptString($invoice->private_notes) !== 'A') {
            throw new RuntimeException();
        }
    }
    $line = InvoiceItemFactory::create();
    $line->product_key = 'FREIGHT';
    $line->quantity = 1;
    $line->cost = $amount;
    $invoice->line_items = [$line];
    $invoice->private_notes = Crypt::encryptString($revision);
    $invoice = $invoice->calc()->getInvoice();

    if ($revision === 'A') {
        $tmp = tempnam(sys_get_temp_dir(), 'hb-');
        try {
            file_put_contents($tmp, $bytes);
            $file = new UploadedFile($tmp, 'delivery.txt', 'text/plain', null, true);
            (new UploadFile($file, UploadFile::DOCUMENT, $owner, $company, $invoice, 'local', false))
                ->handle();
        } finally {
            unlink($tmp);
        }
    } else {
        // Change the bytes in place. Replacing the file under a new name would
        // let an incomplete final file delta pass a two-generation drill.
        $doc = $invoice->documents()->sole();
        if ($doc->disk !== 'local' || !Storage::disk('local')->put($doc->url, $bytes, 'private')) {
            throw new RuntimeException();
        }
    }
    DB::commit();
"""

_READ = r"""
    $invoice = Invoice::where('number', 'HB-2026-001')->sole();
    $client = $invoice->client;
    $doc = $invoice->documents()->sole();
    if ($invoice->is_deleted || $client->is_deleted || $client->trashed()
        || $invoice->company_id != $company->id || $client->company_id != $company->id
        || $doc->company_id != $company->id || $doc->is_public
        || $doc->name !== 'delivery.txt' || $doc->disk !== 'local'
        || $doc->url !== $company->company_key . '/documents/' . $doc->hash
        || !$doc->fileExists()) {
        throw new RuntimeException();
    }
    $content = $doc->getFile();
    if (!is_string($content) || strlen($content) !== (int) $doc->size) {
        throw new RuntimeException();
    }
    // Invoice::calc() updates attributes in memory. Read the persisted value first.
    $stored = (float) $invoice->getRawOriginal('amount');
    echo json_encode([
        'client' => $client->name,
        'invoice' => $invoice->number,
        'currency' => $client->currency()->code,
        'amount' => $stored,
        'calculated' => (float) $invoice->calc()->getTotal(),
        'revision' => Crypt::decryptString($invoice->private_notes),
        'sha256' => hash('sha256', $content),
    ], JSON_THROW_ON_ERROR);
} catch (Throwable $failure) {
    exit(1);
}
"""


def _readback(run: Run, revision: int, script: str) -> None:
    label, amount = _cut(revision)
    try:
        actual = json.loads(run(script), parse_float=Decimal)
    except Exception:
        # The process runner may carry raw documents or keys in its exception.
        raise ValueError("Billing records or attachment unavailable") from None
    if actual != {
        "client": "Lab Freight",
        "invoice": "HB-2026-001",
        "currency": "SGD",
        "amount": Decimal(amount),
        "calculated": Decimal(amount),
        "revision": label,
        "sha256": hashlib.sha256(attachment(revision)).hexdigest(),
    }:
        raise ValueError("Billing records or attachment differ from the expected cut")


def seed(run: Run, revision: int) -> None:
    """Create A or update that same draft and its private document to B."""
    label, amount = _cut(revision)
    encoded = base64.b64encode(attachment(revision)).decode("ascii")
    inputs = (
        f"$revision = '{label}'; $amount = {amount}; $bytes = base64_decode('{encoded}', true);"
    )
    _readback(run, revision, _BOOT + inputs + _SEED + _READ)


def verify(run: Run, revision: int) -> None:
    """Read through Invoice Ninja without sending expected totals or bytes to the app."""
    _readback(run, revision, _BOOT + _READ)
