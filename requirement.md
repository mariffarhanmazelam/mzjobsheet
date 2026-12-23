# Requirement file

## What is needed

1. Get customer details: Name and Phone Number (matching ignores spaces and dashes).
   - If the phone number already exists from an earlier job, automatically fill in the customer's name and reuse that customer record.
   - Allow staff to view all devices and repair jobs sent in by the same customer before.
2. Get device details: Type (Laptop, PC, Printer), Model, Serial Number, and Password (optional, shown as plain text).
3. Get device problem, receiving technician's name, and repair price (RM).
4. Give each job an automatic job number in `YYMMNNN` format with no dashes (for example `2612001`), resetting to `001` each new month.
5. Record timestamps automatically after register (`Pending`), after repair done (`Ready to Pickup`), and after customer pickup (`Done`). No timestamp is recorded when moving to `Working On`.
6. Add a comment section with a timestamp on each submission so technicians can write down repair progress.
7. Job flow: `Pending` after submission → `Working On` when technician starts repair → `Ready to Pickup` when repair is done → `Done` after customer pickup.
8. Search jobs (by job number, customer name, phone number, or serial number) and filter by status.
9. Staff vs Admin rules:
   - Staff mode (default): Delete button is hidden and blocked; status can only move forward.
   - Admin mode (protected by a local Admin password): Can delete a job (with confirmation), move a job status backward (clearing later timestamps so dates stay accurate), and edit or delete progress comments.

## What is not needed

1. Customer access (Can add later for customer check the progress).
2. Email and online payment.

## Background

We are computer shop. We provide service to repair laptop, pc and printer. This system will be used by our technician to track down the repair job. For now, we record this in google sheet.

## Current challenges

Sometimes our technician mistakenly delete the important data.

## Roadblocks

Don't have knowledge in programming

## Limitations

Runs locally in this folder using Python and SQLite, opening in a web browser on Windows (works offline, free, no extra packages needed). Uses test data only, never real customer data.

## Goals

Easy for technician to find the job when customer come to pickup the device.
