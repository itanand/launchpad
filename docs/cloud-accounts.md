# Cloud accounts for Launchpad's Terraform (Phase 13)

Launchpad builds a client's servers in **the client's own** AWS, Azure or Google Cloud account. Per
client account you create, once:

1. **A state bucket** in the client's account. Terraform keeps its state there, with locking, so the
   client (or anyone with the downloaded project) can run the same code. Turn versioning on.
2. **A dedicated credential** that can only build these servers. Add it on **Infrastructure → Cloud
   accounts**. It's encrypted in Launchpad, never shown again, passed to Terraform only as environment
   variables, and masked in every log. Rotate it by editing the account.

The same commands are shown in the UI under "Show how to create the state bucket and credential".

## AWS

```sh
aws s3api create-bucket --bucket <bucket> --region <region> --create-bucket-configuration LocationConstraint=<region>
aws s3api put-bucket-versioning --bucket <bucket> --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket <bucket> --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws iam create-user --user-name launchpad-terraform
aws iam put-user-policy --user-name launchpad-terraform --policy-name launchpad-terraform \
  --policy-document file://launchpad-terraform-policy.json
aws iam create-access-key --user-name launchpad-terraform
```

`launchpad-terraform-policy.json`: a starting point. It covers what the module creates; if a plan
reports `AccessDenied` for an action, add that action rather than widening to `ec2:*`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Sid": "Read", "Effect": "Allow", "Action": ["ec2:Describe*", "ec2:Get*"], "Resource": "*"},
    {"Sid": "Build", "Effect": "Allow", "Resource": "*", "Action": [
      "ec2:CreateVpc", "ec2:DeleteVpc", "ec2:ModifyVpcAttribute",
      "ec2:CreateSubnet", "ec2:DeleteSubnet", "ec2:ModifySubnetAttribute",
      "ec2:CreateInternetGateway", "ec2:DeleteInternetGateway", "ec2:AttachInternetGateway", "ec2:DetachInternetGateway",
      "ec2:CreateRouteTable", "ec2:DeleteRouteTable", "ec2:CreateRoute", "ec2:DeleteRoute",
      "ec2:AssociateRouteTable", "ec2:DisassociateRouteTable",
      "ec2:CreateSecurityGroup", "ec2:DeleteSecurityGroup",
      "ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress",
      "ec2:AuthorizeSecurityGroupEgress", "ec2:RevokeSecurityGroupEgress", "ec2:ModifySecurityGroupRules",
      "ec2:ImportKeyPair", "ec2:DeleteKeyPair",
      "ec2:RunInstances", "ec2:TerminateInstances", "ec2:StartInstances", "ec2:StopInstances",
      "ec2:ModifyInstanceAttribute", "ec2:ModifyInstanceMetadataOptions", "ec2:ModifyVolume",
      "ec2:AllocateAddress", "ec2:ReleaseAddress", "ec2:AssociateAddress", "ec2:DisassociateAddress",
      "ec2:CreateTags", "ec2:DeleteTags"
    ]},
    {"Sid": "DNS", "Effect": "Allow", "Resource": "*", "Action": [
      "route53:ListHostedZones", "route53:GetHostedZone", "route53:ListResourceRecordSets",
      "route53:ChangeResourceRecordSets", "route53:GetChange", "route53:ListTagsForResource"
    ]},
    {"Sid": "StateList", "Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::<bucket>"},
    {"Sid": "State", "Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
     "Resource": "arn:aws:s3:::<bucket>/launchpad/*"}
  ]
}
```

In Launchpad: access key ID + secret access key, bucket, bucket region, key prefix (`launchpad`).
Locking uses S3's own lock file (`use_lockfile`), so no DynamoDB table is needed.

## Azure

```sh
az group create -n tfstate-rg -l <region>
az storage account create -n <storageaccount> -g tfstate-rg --sku Standard_LRS --allow-blob-public-access false --min-tls-version TLS1_2
az storage container create -n tfstate --account-name <storageaccount> --auth-mode login
az ad sp create-for-rbac -n launchpad-terraform --role Contributor --scopes /subscriptions/<subscription-id>
az role assignment create --assignee <appId> --role "Storage Blob Data Contributor" \
  --scope $(az storage account show -n <storageaccount> -g tfstate-rg --query id -o tsv)
```

In Launchpad: tenant ID, subscription ID, client (app) ID and client secret from `create-for-rbac`;
the state resource group, storage account and container. The state backend authenticates with the
service principal (`use_azuread_auth`), not storage keys. For tighter scope, give Contributor on one
resource group per client instead of the subscription (the module creates `lp-<stack>-rg`, so the
group must then be pre-created and the module changed: not done yet).

## Google Cloud

```sh
gcloud storage buckets create gs://<bucket> --location=<region> --uniform-bucket-level-access
gcloud storage buckets update gs://<bucket> --versioning
gcloud iam service-accounts create launchpad-terraform --project <project>
SA=launchpad-terraform@<project>.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding <project> --member=serviceAccount:$SA --role=roles/compute.admin
gcloud projects add-iam-policy-binding <project> --member=serviceAccount:$SA --role=roles/dns.admin   # only for DNS
gcloud storage buckets add-iam-policy-binding gs://<bucket> --member=serviceAccount:$SA --role=roles/storage.objectAdmin
gcloud iam service-accounts keys create key.json --iam-account=$SA
```

In Launchpad: project ID, the bucket, and the contents of `key.json` (then delete the file). The
Compute Engine API (and Cloud DNS API, for DNS) must be enabled in the project.

## Launchpad's own address

Set `IAC_SSH_ALLOWED_CIDRS` on the Launchpad host to its public egress IP (e.g. `43.204.144.207/32`).
It's added to every stack's SSH rule, so preflight and the install can reach the new servers. Engineers'
office/VPN addresses are added per stack.

## Checking the Terraform code

```sh
docker compose exec worker sh /terraform/validate.sh   # fmt, init (pinned providers) and validate, all three clouds
```
