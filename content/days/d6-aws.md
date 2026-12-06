---
lesson: 16
day: 6
title: Amazon S3 for application developers
summary: Buckets, keys and consistency, uploading, streaming and listing with boto3, presigned URLs for direct browser upload and download, locking a bucket down, lifecycle rules, events and tests with moto.
time: 2 h
tools: [Amazon S3, boto3, presigned URLs, bucket policies, lifecycle rules, moto]
project: p6
---

## Why it matters

Almost every backend on AWS stores files in S3: invoices, uploads, exports, data for analytics, and large message payloads that don't fit in a queue. The things that come up in code reviews and interviews are presigned URLs, keeping buckets private, streaming big objects without loading them into memory, and IAM permissions scoped to a prefix.

## Key concepts

- **Bucket + key = object.** There are no real folders; `invoices/2026/12/abc.csv` is one key, and the `/` is a convention that the console and `Prefix` filters understand.
- **Strong read-after-write consistency** for all operations since December 2020: once a `PUT` succeeds, every read sees it.
- **Private by default.** Since April 2023, new buckets have Block Public Access on and ACLs disabled (bucket owner owns every object). Since January 2023, every new object is encrypted at rest (SSE-S3). Use SSE-KMS when you need key-level access control or audit.
- **Presigned URLs** let a client `GET` or `PUT`/`POST` one object directly, for a limited time, without AWS credentials. The URL is signed with *your* credentials; it stops working when it expires **or when those credentials expire**, whichever comes first. On ECS, task-role credentials are temporary, so keep expiry short.
- **Performance:** at least 3,500 writes and 5,500 reads per second per prefix, scaling automatically. You no longer need random key prefixes.
- **Storage classes and lifecycle:** Standard, Intelligent-Tiering, Standard-IA, the Glacier classes. Lifecycle rules move or expire objects by age and prefix.
- **Events:** S3 can notify SQS, SNS, Lambda or EventBridge when objects are created or deleted, which is how upload-triggered processing starts.

## Tutorial: invoices in S3

```python
# src/orderflow/invoices.py
import csv
import io

from mypy_boto3_s3 import S3Client

from orderflow.domain import Order


def render_invoice(order: Order) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["order_id", "sku", "quantity", "unit_price", "line_total"])
    for item in order.items:
        writer.writerow([order.id, item.sku, item.quantity, item.unit_price.amount, item.total.amount])
    writer.writerow([order.id, "TOTAL", "", "", order.total().amount])
    return buffer.getvalue().encode()


def invoice_key(order: Order) -> str:
    # Deterministic: a retried or duplicated message overwrites the same object (idempotent)
    return f"invoices/{order.created_at:%Y/%m}/{order.id}.csv"


def store_invoice(s3: S3Client, bucket: str, order: Order) -> str:
    key = invoice_key(order)
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=render_invoice(order),
        ContentType="text/csv",
        Metadata={"order-id": str(order.id)},
    )
    return key


def invoice_download_url(s3: S3Client, bucket: str, key: str, minutes: int = 15) -> str:
    return s3.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": bucket,
            "Key": key,
            "ResponseContentDisposition": 'attachment; filename="invoice.csv"',
        },
        ExpiresIn=minutes * 60,
    )
```

The API returns the download URL instead of streaming the file through your containers:

```python
from botocore.exceptions import ClientError

# S3Dep and SettingsDep are Annotated dependencies like DbSession:
# one boto3 S3 client per process, and get_settings().


@app.get("/orders/{order_id}/invoice")
def get_invoice(order_id: UUID, session: DbSession, s3: S3Dep, settings: SettingsDep) -> dict[str, str]:
    order = SqlOrders(session).get(order_id)
    if order is None:
        raise HTTPException(404, "order not found")
    key = invoice_key(order)
    try:
        s3.head_object(Bucket=settings.invoice_bucket, Key=key)
    except ClientError:
        raise HTTPException(404, "invoice not ready yet") from None
    return {"url": invoice_download_url(s3, settings.invoice_bucket, key)}
```

### Direct uploads from a browser

Letting clients upload straight to S3 keeps large bodies off your API. A presigned **POST** can also enforce size and type:

```python
post = s3.generate_presigned_post(
    Bucket=bucket,
    Key=f"uploads/{customer_id}/{uuid4()}.csv",
    Fields={"Content-Type": "text/csv"},
    Conditions=[{"Content-Type": "text/csv"}, ["content-length-range", 1, 5 * 1024 * 1024]],
    ExpiresIn=600,
)
# -> {"url": "https://...", "fields": {...}}: the browser sends a multipart form with these
#    fields plus the file. S3 rejects anything over 5 MB or with another content type.
```

An S3 event notification on the `uploads/` prefix can then put a message on SQS for a worker to validate and import the file.

### Big objects and listings

```python
from boto3.s3.transfer import TransferConfig

# Upload: managed transfer switches to parallel multipart above the threshold
s3.upload_file("export.parquet", bucket, "exports/2026-12.parquet",
               Config=TransferConfig(multipart_threshold=16 * 1024 * 1024))

# Download: stream in chunks instead of .read() on a 2 GB object
body = s3.get_object(Bucket=bucket, Key="exports/2026-12.parquet")["Body"]
with open("/tmp/export.parquet", "wb") as out:
    for chunk in body.iter_chunks(chunk_size=1024 * 1024):
        out.write(chunk)

# List: results come in pages of up to 1,000 keys
for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix="invoices/2026/12/"):
    for obj in page.get("Contents", []):
        print(obj["Key"], obj["Size"])
```

### Least-privilege access for the app

The worker needs to write and read invoices, nothing else:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": "arn:aws:s3:::orderflow-dev-invoices-abc123/invoices/*"
    }
  ]
}
```

Add a bucket policy that denies any request not made over TLS (`"Condition": {"Bool": {"aws:SecureTransport": "false"}}` with `"Effect": "Deny"`), and a lifecycle rule that aborts incomplete multipart uploads after a few days, since those parts are billed until cleaned up. Tomorrow's Terraform does both.

### Testing with moto

```python
# tests/test_invoices.py
from decimal import Decimal

import boto3
from moto import mock_aws

from orderflow.domain import LineItem, Money, Order
from orderflow.invoices import invoice_download_url, store_invoice


@mock_aws
def test_store_invoice_and_presign() -> None:
    s3 = boto3.client("s3", region_name="ap-southeast-2")
    s3.create_bucket(Bucket="inv", CreateBucketConfiguration={"LocationConstraint": "ap-southeast-2"})
    order = Order(customer_id="c-1", items=[LineItem("A", 2, Money(Decimal("9.99")))])

    key = store_invoice(s3, "inv", order)

    body = s3.get_object(Bucket="inv", Key=key)["Body"].read().decode()
    assert "TOTAL" in body and "19.98" in body
    assert "X-Amz-Signature" in invoice_download_url(s3, "inv", key)
```

## On the job

> When a presigned URL "randomly" stops working before its expiry, check which credentials signed it. URLs signed with temporary credentials (ECS task roles, Lambda, SSO sessions) die with those credentials. Keep expiries in minutes and generate a fresh URL per request.

## Hands-on lab (45 min)

1. Write `invoices.py` and the moto test; make it pass with Mypy strict (install `boto3-stubs[s3]`).
2. In the Compose stack, have the worker call `store_invoice` when it handles `order.paid`, then list the bucket with the AWS CLI against the emulator.
3. Add the `GET /orders/{id}/invoice` endpoint and open the returned URL (against the emulator the URL points at `aws:5000`; replace the host with `localhost:5000` to try it from your laptop).
4. Generate a presigned POST and upload a file with `curl -F` using the returned fields, then try a 6 MB file and see S3 refuse it.

## Check yourself

```quiz
? A presigned GET URL was created with `ExpiresIn` of 7 days by code running under an ECS task role. It stops working after a few hours. Why?
- S3 caps all presigned URLs at one hour
* The URL was signed with temporary credentials, and it stops working when they expire
- The object was moved to Glacier
- Presigned URLs only work once
> A presigned URL is only as long-lived as the credentials that signed it. Keep expiries short and sign per request.

? What's the main benefit of letting browsers upload to S3 with a presigned POST?
- Uploads become free
* Large bodies go straight to S3 instead of through your API containers, with size and type limits enforced by S3
- It removes the need for a bucket policy
- It encrypts the file twice
> Your service only signs the request. S3 does the heavy lifting and checks the conditions.

? Which permission set is right for a worker that writes and reads invoices under `invoices/`?
- `s3:*` on the bucket
- `s3:PutObject` and `s3:GetObject` on `*`
* `s3:PutObject` and `s3:GetObject` on `arn:aws:s3:::bucket/invoices/*`
- `AmazonS3FullAccess`
> Scope actions to what the code calls and resources to the prefix it uses.

? Why is the invoice key built only from the order (`invoices/2026/12/<order-id>.csv`)?
- S3 requires dated prefixes
* A duplicate or retried message writes the same object, so processing stays idempotent
- It makes listing faster
- Keys can't contain random values
> A deterministic key turns "write twice" into "overwrite with identical content".
```

## Go deeper

- [Amazon S3 user guide](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html)
- [Sharing objects with presigned URLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ShareObjectPreSignedURL.html)
- [Blocking public access](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html)
- [S3 performance guidelines](https://docs.aws.amazon.com/AmazonS3/latest/userguide/optimizing-performance.html)
- [boto3 S3 client](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/s3.html)

---
lesson: 17
day: 6
title: Terraform fundamentals
summary: Providers, resources, data sources, variables, outputs and locals; state, plan and apply; an S3 backend with native locking; for_each, modules, moved and import blocks, and structuring environments.
time: 2 h
tools: [Terraform, AWS provider 6, S3 backend, for_each, modules, moved blocks]
project: p6
---

## Why it matters

The job post's last word is Terraform: the platform's infrastructure is code, reviewed in pull requests like the application. As a backend engineer you'll add queues, buckets, IAM permissions and environment variables for your services, read `plan` output in reviews, and occasionally untangle state. You don't need to design the whole landing zone, but you need to be safe and fluent.

## Key concepts

- **Declarative:** you describe the end state; Terraform works out the create, update and delete calls.
- **Providers** talk to APIs (`hashicorp/aws`). **Resources** are things Terraform manages; **data sources** read things it doesn't.
- **State** maps your code to real resource IDs. It holds sensitive values, so it lives in an encrypted, versioned S3 bucket, never in git. **Locking** stops two people applying at once. Since Terraform 1.10 the S3 backend locks with a lock file in the bucket (`use_lockfile = true`); DynamoDB locking is deprecated.
- **Plan, then apply.** `plan` shows the diff; read every `-/+` (replace) and `-` (destroy) line. In CI, save the plan and apply exactly that file.
- **Variables** are inputs, **outputs** are results, **locals** are named expressions.
- **`for_each`** creates one resource per map entry, keyed by name (stable); **`count`** keys by index (inserting an item shifts everything after it).
- **Modules** are reusable folders of Terraform with inputs and outputs.
- **Refactoring:** a `moved` block renames a resource address without destroying it; an `import` block adopts something created by hand.
- **OpenTofu** is an open-source fork with the same language; most of this lesson applies to both.

## Tutorial: queues and a bucket as code

```text
infra/
  envs/dev/
    versions.tf      # Terraform and provider versions, backend
    variables.tf
    main.tf
    outputs.tf
```

```hcl
# versions.tf
terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
  backend "s3" {
    bucket       = "orderflow-tfstate-123456789012"   # created once, by hand (below)
    key          = "orderflow/dev/terraform.tfstate"
    region       = "ap-southeast-2"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "orderflow", Environment = var.environment, ManagedBy = "terraform" }
  }
}
```

```hcl
# variables.tf
variable "region" {
  type    = string
  default = "ap-southeast-2"
}

variable "environment" {
  type    = string
  default = "dev"
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging or prod."
  }
}

variable "queues" {
  type = map(object({
    visibility_timeout = number
    max_receive_count  = number
  }))
  default = {
    events = { visibility_timeout = 60, max_receive_count = 5 }
  }
}
```

```hcl
# main.tf
locals {
  name = "orderflow-${var.environment}"
}

resource "aws_sqs_queue" "dlq" {
  for_each                  = var.queues
  name                      = "${local.name}-${each.key}-dlq"
  message_retention_seconds = 1209600 # 14 days, the maximum
}

resource "aws_sqs_queue" "main" {
  for_each                   = var.queues
  name                       = "${local.name}-${each.key}"
  visibility_timeout_seconds = each.value.visibility_timeout
  receive_wait_time_seconds  = 20
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq[each.key].arn
    maxReceiveCount     = each.value.max_receive_count
  })
}

resource "aws_s3_bucket" "invoices" {
  bucket_prefix = "${local.name}-invoices-"
  force_destroy = var.environment != "prod" # lets "destroy" empty the bucket outside prod
}

resource "aws_s3_bucket_public_access_block" "invoices" {
  bucket                  = aws_s3_bucket.invoices.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

data "aws_iam_policy_document" "invoices_tls_only" {
  statement {
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.invoices.arn, "${aws_s3_bucket.invoices.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "invoices" {
  bucket = aws_s3_bucket.invoices.id
  policy = data.aws_iam_policy_document.invoices_tls_only.json
}

resource "aws_s3_bucket_lifecycle_configuration" "invoices" {
  bucket = aws_s3_bucket.invoices.id

  rule {
    id     = "invoices-to-infrequent-access"
    status = "Enabled"
    filter {
      prefix = "invoices/"
    }
    transition {
      days          = 90
      storage_class = "STANDARD_IA"
    }
  }

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}
```

```hcl
# outputs.tf
output "queue_urls" {
  value = { for name, queue in aws_sqs_queue.main : name => queue.url }
}

output "invoice_bucket" {
  value = aws_s3_bucket.invoices.bucket
}
```

### The workflow

```bash
# once per account: a versioned bucket for state
aws s3api create-bucket --bucket orderflow-tfstate-123456789012 --region ap-southeast-2 \
  --create-bucket-configuration LocationConstraint=ap-southeast-2
aws s3api put-bucket-versioning --bucket orderflow-tfstate-123456789012 \
  --versioning-configuration Status=Enabled

cd infra/envs/dev
terraform init                 # downloads providers, configures the backend
terraform fmt -recursive       # canonical formatting (CI runs fmt -check)
terraform validate             # syntax and type checks, no AWS calls
terraform plan -out=tfplan     # read it!
terraform apply tfplan         # applies exactly what you reviewed
terraform output queue_urls
terraform state list
terraform destroy              # at the end of the lab
```

### Reading a plan

```text
  # aws_sqs_queue.main["events"] will be updated in-place
  ~ resource "aws_sqs_queue" "main" {
      ~ visibility_timeout_seconds = 60 -> 120
    }

  # aws_s3_bucket.invoices must be replaced
-/+ resource "aws_s3_bucket" "invoices" {
      ~ bucket_prefix = "orderflow-dev-invoices-" -> "orderflow-dev-inv-" # forces replacement
```

`~` is an in-place update, `+` create, `-` destroy, and `-/+` **replace**: destroy and recreate. A replaced bucket or database means data loss. Stop and ask why whenever you see `forces replacement` on something stateful, and protect such resources with `lifecycle { prevent_destroy = true }` in production.

### Refactoring without destroying

You started with a single `resource "aws_sqs_queue" "events"` and moved to `for_each`. Without help, Terraform plans to destroy the old queue and create a new one. Tell it the address changed:

```hcl
moved {
  from = aws_sqs_queue.events
  to   = aws_sqs_queue.main["events"]
}

import {
  to = aws_s3_bucket.legacy_exports
  id = "orderflow-legacy-exports" # a bucket someone created in the console
}
```

### Environments and modules

Keep one state per environment (`envs/dev`, `envs/staging`, `envs/prod`), each calling shared modules with different inputs:

```hcl
module "messaging" {
  source      = "../../modules/messaging"
  environment = var.environment
  queues      = var.queues
}
# use its outputs as module.messaging.queue_urls
```

Workspaces (`terraform workspace new staging`) share one backend configuration and are handy for short-lived copies, but separate folders make differences between environments explicit and limit the blast radius of a mistake.

## On the job

> When you review a Terraform pull request, read the plan output that CI posts, not just the code: a one-line change to a name can replace a database. Check that IAM policies grant specific actions on specific ARNs, and that nothing sensitive is in an `output` without `sensitive = true`.

## Hands-on lab (60 min)

Use a sandbox AWS account with a budget alert; SQS and S3 at this scale cost cents.

1. Create the state bucket, write the four files, then `init`, `plan` and `apply`.
2. Add a second queue (`invoices`) to `var.queues`, plan, and confirm only new resources appear.
3. Change the events queue's visibility timeout and read the in-place update in the plan.
4. Rename the queue resource from `main` to `work`, run plan, and see the destroy and create. Add a `moved` block and plan again: no changes.
5. Run `terraform plan` from two terminals at once and watch the lock error, then `terraform destroy`.

## Check yourself

```quiz
? Where should Terraform state for a team live?
- In the git repository next to the code
- On the laptop of whoever applies
* In an encrypted, versioned remote backend such as S3, with locking
- In the Terraform registry
> State holds resource IDs and often secrets, and several people need it. Remote, versioned, locked.

? The plan shows `-/+ aws_db_instance.main` with `forces replacement`. What does that mean?
- The database will be updated in place
* The database will be destroyed and recreated, losing its data unless you act
- Terraform will take a snapshot first automatically
- Nothing; it's cosmetic
> Replacement of a stateful resource is the most dangerous line in any plan. Find the attribute that forces it.

? Why prefer `for_each` over `count` for a set of named queues?
- `count` can't create SQS queues
* `for_each` keys resources by name, so adding or removing one doesn't shift or recreate the others
- `for_each` is faster
- `count` doesn't support outputs
> With `count`, removing item 0 renumbers everything after it and Terraform plans replacements.

? You renamed a resource in code. How do you stop Terraform destroying and recreating it?
- Run `terraform import`
* Add a `moved` block from the old address to the new one
- Delete the state file
- Use `-target`
> `moved` records the rename in code, so every environment's state is updated on the next apply.
```

## Go deeper

- [Terraform: get started on AWS](https://developer.hashicorp.com/terraform/tutorials/aws-get-started)
- [S3 backend and state locking](https://developer.hashicorp.com/terraform/language/backend/s3)
- [The for_each meta-argument](https://developer.hashicorp.com/terraform/language/meta-arguments/for_each)
- [Refactoring with moved blocks](https://developer.hashicorp.com/terraform/language/modules/develop/refactoring)
- [AWS provider documentation](https://registry.terraform.io/providers/hashicorp/aws/latest/docs)

---
lesson: 18
day: 6
title: Deploying orderflow to AWS with Terraform
summary: ECR, ECS Fargate behind an ALB, RDS PostgreSQL with a managed secret, task and execution roles, a migration task, logs, and a GitHub Actions deploy with OIDC; then cost and teardown.
time: 2.5 h
tools: [Amazon ECR, ECS Fargate, ALB, RDS PostgreSQL, Secrets Manager, IAM, CloudWatch Logs, GitHub OIDC]
project: p6
---

## Why it matters

This is where every piece of the week meets: the image from day 4, the database from day 3, the queue and bucket from days 5 and 6, all described in Terraform. Being able to explain this architecture, and to say what each IAM role is for, is a strong signal in an interview for this job.

## Key concepts

- **Amazon ECR** stores your images. Tag with the git SHA and make tags immutable.
- **ECS Fargate** runs containers without servers. A **task definition** describes containers (image, CPU, memory, environment, secrets, logs); a **service** keeps N tasks running, registers them with a load balancer and rolls out new versions. Each task gets its own network interface (`awsvpc` mode) and security group.
- **Two IAM roles per task:**
  - The **execution role** is used *by ECS* to start the task: pull from ECR, write logs, read the secrets it injects.
  - The **task role** is used *by your code* through the SDK: SQS, S3 and anything else the app calls. Least privilege goes here.
- **RDS PostgreSQL** with `manage_master_user_password` keeps the password in Secrets Manager, rotated by RDS. ECS injects one key of that JSON secret as an environment variable.
- **ALB** routes HTTP to healthy tasks; its target group checks `/healthz`.
- **Networking for the lab:** the default VPC has only public subnets, so tasks get public IPs to reach ECR without a NAT gateway, while security groups allow traffic only from the ALB. Production uses private subnets with NAT or VPC endpoints.

```text
Internet -> ALB (SG: 80 from anywhere) -> ECS service "api" (SG: 8000 from ALB only)
                                            |-> RDS PostgreSQL (SG: 5432 from app SG only)
            ECS service "worker" -----------|-> SQS queue + DLQ
                                            |-> S3 invoices bucket
            One-off ECS task: alembic upgrade head
            Logs from every container -> CloudWatch Logs
```

## Tutorial: the Terraform

Add these to `infra/envs/dev` alongside yesterday's queue and bucket. Add `variable "image_tag" { type = string }` to `variables.tf`.

**The application reads the password separately.** RDS's secret holds the username and password as JSON, so ECS injects only the password; the settings put it into the URL:

```python
# src/orderflow/settings.py (additions)
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    ...
    db_password: str | None = None         # ORDERFLOW_DB_PASSWORD, injected by ECS

    @property
    def sqlalchemy_url(self) -> str:
        url = make_url(self.database_url)
        if self.db_password:
            url = url.set(password=self.db_password)
        return url.render_as_string(hide_password=False)
```

Use `get_settings().sqlalchemy_url` in `database.py` and `migrations/env.py` from now on.

```hcl
# network.tf: the default VPC, and three security groups
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

resource "aws_security_group" "alb" {
  name   = "${local.name}-alb"
  vpc_id = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "alb_http" {
  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
}

resource "aws_security_group" "app" {
  name   = "${local.name}-app"
  vpc_id = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "app_from_alb" {
  security_group_id            = aws_security_group.app.id
  referenced_security_group_id = aws_security_group.alb.id
  from_port                    = 8000
  to_port                      = 8000
  ip_protocol                  = "tcp"
}

resource "aws_security_group" "db" {
  name   = "${local.name}-db"
  vpc_id = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_app" {
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = aws_security_group.app.id
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "all_out" {
  for_each          = { alb = aws_security_group.alb.id, app = aws_security_group.app.id }
  security_group_id = each.value
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}
```

```hcl
# database.tf
resource "aws_db_subnet_group" "db" {
  name       = local.name
  subnet_ids = data.aws_subnets.default.ids
}

resource "aws_db_instance" "db" {
  identifier                  = local.name
  engine                      = "postgres"
  engine_version              = "17"
  instance_class              = "db.t4g.micro"
  allocated_storage           = 20
  storage_encrypted           = true
  db_name                     = "orderflow"
  username                    = "orderflow"
  manage_master_user_password = true # password lives in Secrets Manager
  db_subnet_group_name        = aws_db_subnet_group.db.name
  vpc_security_group_ids      = [aws_security_group.db.id]
  publicly_accessible         = false
  backup_retention_period     = 1
  skip_final_snapshot         = true  # lab only
  deletion_protection         = false # lab only; true in production
}
```

```hcl
# iam.tf
data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# Used by ECS to start tasks: pull images, write logs, read the injected secret
resource "aws_iam_role" "execution" {
  name               = "${local.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secret" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_db_instance.db.master_user_secret[0].secret_arn]
  }
}

resource "aws_iam_role_policy" "execution_secret" {
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secret.json
}

# Used by your code through boto3
resource "aws_iam_role" "task" {
  name               = "${local.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    actions = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage",
    "sqs:ChangeMessageVisibility", "sqs:GetQueueUrl", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.main["events"].arn]
  }
  statement {
    actions   = ["s3:PutObject", "s3:GetObject"]
    resources = ["${aws_s3_bucket.invoices.arn}/invoices/*"]
  }
}

resource "aws_iam_role_policy" "task" {
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}
```

```hcl
# ecs.tf
resource "aws_ecr_repository" "app" {
  name                 = "orderflow"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # lab only
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${local.name}"
  retention_in_days = 14
}

resource "aws_ecs_cluster" "main" {
  name = local.name
}

locals {
  image = "${aws_ecr_repository.app.repository_url}:${var.image_tag}"
  container_common = {
    image     = local.image
    essential = true
    environment = [
      { name = "ORDERFLOW_DATABASE_URL", value = "postgresql+psycopg://orderflow@${aws_db_instance.db.address}:5432/orderflow" },
      { name = "ORDERFLOW_EVENTS_QUEUE", value = aws_sqs_queue.main["events"].name },
      { name = "ORDERFLOW_INVOICE_BUCKET", value = aws_s3_bucket.invoices.bucket },
    ]
    secrets = [
      { name = "ORDERFLOW_DB_PASSWORD", valueFrom = "${aws_db_instance.db.master_user_secret[0].secret_arn}:password::" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.app.name
        "awslogs-region"        = var.region
        "awslogs-stream-prefix" = "orderflow"
      }
    }
  }
}

resource "aws_ecs_task_definition" "api" {
  family                   = "${local.name}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64" # Graviton; build the image with --platform linux/arm64
  }
  container_definitions = jsonencode([merge(local.container_common, {
    name         = "api"
    portMappings = [{ containerPort = 8000, protocol = "tcp" }]
  })])
}

resource "aws_ecs_task_definition" "worker" {
  family                   = "${local.name}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }
  container_definitions = jsonencode([merge(local.container_common, {
    name        = "worker"
    command     = ["python", "-m", "orderflow.worker"]
    stopTimeout = 60 # long polling (20 s) plus one batch of work
  })])
}

resource "aws_lb" "api" {
  name               = local.name
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = data.aws_subnets.default.ids
}

resource "aws_lb_target_group" "api" {
  name                 = local.name
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = data.aws_vpc.default.id
  deregistration_delay = 30
  health_check {
    path                = "/healthz"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.api.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

resource "aws_ecs_service" "api" {
  name            = "api"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.api.arn
  desired_count   = 2
  launch_type     = "FARGATE"
  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = true # lab: no NAT gateway in the default VPC
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true # a release whose tasks keep failing rolls itself back
  }
  depends_on = [aws_lb_listener.http]
}

resource "aws_ecs_service" "worker" {
  name            = "worker"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.worker.arn
  desired_count   = 1
  launch_type     = "FARGATE"
  network_configuration {
    subnets          = data.aws_subnets.default.ids
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = true
  }
}

output "alb_url" {
  value = "http://${aws_lb.api.dns_name}"
}

output "migration_network" {
  value = "awsvpcConfiguration={subnets=[${join(",", data.aws_subnets.default.ids)}],securityGroups=[${aws_security_group.app.id}],assignPublicIp=ENABLED}"
}
```

### First deploy, by hand

```bash
cd infra/envs/dev
REGION=ap-southeast-2
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGISTRY=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com
TAG=$(git rev-parse --short HEAD)

terraform apply -target=aws_ecr_repository.app -var image_tag=$TAG   # the repository must exist first
aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $REGISTRY
docker buildx build --platform linux/arm64 -t $REGISTRY/orderflow:$TAG --push ../../..
terraform apply -var image_tag=$TAG

# migrations: a one-off task from the worker definition with a different command
TASK=$(aws ecs run-task --cluster orderflow-dev --launch-type FARGATE \
  --task-definition orderflow-dev-worker \
  --network-configuration "$(terraform output -raw migration_network)" \
  --overrides '{"containerOverrides":[{"name":"worker","command":["alembic","upgrade","head"]}]}' \
  --query 'tasks[0].taskArn' --output text)
aws ecs wait tasks-stopped --cluster orderflow-dev --tasks $TASK
aws ecs describe-tasks --cluster orderflow-dev --tasks $TASK --query 'tasks[0].containers[0].exitCode'

curl "$(terraform output -raw alb_url)/healthz"
aws logs tail /ecs/orderflow-dev --follow
```

### Deploys from CI, without stored keys

GitHub Actions gets short-lived AWS credentials through OpenID Connect. In Terraform, trust GitHub's identity provider and only your repository's `main` branch:

```hcl
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:GenEmber77/orderflow:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name               = "${local.name}-github-deploy"
  assume_role_policy = data.aws_iam_policy_document.github_assume.json
}
# attach the permissions the deploy needs: ECR push, ECS, and Terraform's state bucket
```

```yaml
# .github/workflows/deploy.yml
name: deploy
on:
  push: {branches: [main]}
permissions:
  id-token: write          # lets the job request an OIDC token
  contents: read
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
      - uses: aws-actions/configure-aws-credentials@v4
        with:
          role-to-assume: arn:aws:iam::123456789012:role/orderflow-dev-github-deploy
          aws-region: ap-southeast-2
      - uses: aws-actions/amazon-ecr-login@v2
        id: ecr
      - uses: docker/setup-qemu-action@v3
      - uses: docker/setup-buildx-action@v3
      - run: docker buildx build --platform linux/arm64 --push -t ${{ steps.ecr.outputs.registry }}/orderflow:${{ github.sha }} .
      - uses: hashicorp/setup-terraform@v3
      - run: terraform -chdir=infra/envs/dev init
      - run: terraform -chdir=infra/envs/dev apply -auto-approve -var image_tag=${{ github.sha }}
```

A mature pipeline adds: run the migration task and wait for it before `apply`, post the plan on pull requests, and require approval before production.

### Other ways to run it

| Option | Fits when |
|---|---|
| ECS Fargate (this lesson) | Long-running APIs and workers, steady traffic, containers you already build |
| Lambda + API Gateway (FastAPI through the Mangum adapter, workers as SQS-triggered functions) | Spiky or low traffic, pay per request; watch cold starts, the 15-minute limit and database connection counts (RDS Proxy) |
| EKS (Kubernetes) | The company already standardises on Kubernetes |

### Cost and teardown

A small lab stack (an ALB, a `db.t4g.micro` instance, three small Fargate tasks, public IPv4 addresses, logs) costs a few US dollars per day in Sydney. Apply in the morning, destroy in the evening:

```bash
terraform destroy -var image_tag=$TAG
```

## On the job

> If tasks start and stop in a loop, look at the stopped task's reason in the ECS console or `aws ecs describe-tasks`: `CannotPullContainerError` (image tag or network to ECR), `ResourceInitializationError` (secrets the execution role can't read), or the container's exit code plus its last log lines. If tasks run but the target group says unhealthy, check the security group from ALB to app and the health-check path.

## Hands-on lab (2 h, in your sandbox account)

1. Add the settings change and switch `database.py` and `env.py` to `sqlalchemy_url`; run the tests again.
2. Add the Terraform files, then do the first deploy by hand as above.
3. Create an order through the ALB URL, pay it, and find the invoice in S3 and the log lines in CloudWatch for that order ID.
4. Stop one API task in the console and watch the service replace it while the ALB keeps answering.
5. Deploy a broken image (a typo in `CMD`) and watch the circuit breaker roll back.
6. `terraform destroy`, and confirm in the console that nothing billable is left.

## Check yourself

```quiz
? The worker gets `AccessDenied` calling `sqs:ReceiveMessage`. Which role needs the permission?
- The ECS execution role
* The ECS task role
- The ALB's role
- The GitHub deploy role
> Calls made by your code through the SDK use the task role. The execution role is for ECS itself.

? Tasks fail with `ResourceInitializationError: unable to pull secrets`. Which role is missing a permission?
* The execution role needs `secretsmanager:GetSecretValue` on the secret
- The task role needs `secretsmanager:GetSecretValue`
- The ALB needs access to Secrets Manager
- RDS needs `ecs:RunTask`
> ECS reads injected secrets before your code starts, using the execution role.

? How does the pipeline authenticate to AWS without stored access keys?
- It uses the root account's keys from a GitHub secret
* GitHub's OIDC token is exchanged for a short-lived role session, restricted to the repository and branch
- ECR issues a permanent password
- Terraform Cloud injects keys automatically
> `configure-aws-credentials` with `role-to-assume` and `id-token: write` performs `AssumeRoleWithWebIdentity`.

? Why are migrations run as a one-off task rather than at API start-up?
- Fargate can't run Alembic inside a service
* Several API tasks would race to migrate, and a failed migration would crash-loop the service instead of stopping the release
- Migrations need the ALB
- ECS services can't reach RDS
> One controlled run, checked for success before new code starts.
```

## Go deeper

- [Amazon ECS task execution IAM role](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_execution_IAM_role.html) and [task IAM role](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-iam-roles.html)
- [Passing Secrets Manager secrets to ECS containers](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/secrets-envvar-secrets-manager.html)
- [RDS password management with Secrets Manager](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/rds-secrets-manager.html)
- [ECS deployment circuit breaker](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/deployment-circuit-breaker.html)
- [Configuring OpenID Connect in AWS for GitHub Actions](https://docs.github.com/en/actions/security-for-github-actions/security-hardening-your-deployments/configuring-openid-connect-in-amazon-web-services)
- [Terraform AWS provider: aws_ecs_task_definition](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/ecs_task_definition)
