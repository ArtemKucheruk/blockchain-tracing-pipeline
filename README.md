# Blockchain tracing pipeline

Data Engineering project, Thomas More, 2026–2027. This README lists the AWS services used and how to deploy them.

## AWS services

Region: `us-east-1`. Everything runs in the AWS Academy Learner Lab.

| Service | What it is used for | Settings | Defined in |
|---|---|---|---|
| **S3** (data bucket) | raw API responses, cleaned Parquet files, graph exports, deployment packages | private, default encryption (SSE-S3); created outside CloudFormation, so deleting the stack keeps the data | `infra/deploy.sh` |
| **S3** (static website) | hosts the HTML, CSS and JavaScript | public read, website hosting with `index.html`; holds no data | `infra/template.yaml` |
| **Lambda** | `bybit-trace-crawler`, `bybit-trace-public-fetch`, `bybit-trace-cleaner` | Python 3.12, 15 min timeout; 512, 256 and 3008 MB memory | `infra/template.yaml` |
| **Lambda layer** | AWS SDK for pandas (pandas and pyarrow), for the cleaner | AWS-managed, `AWSSDKPandas-Python312:33` | `infra/template.yaml` |
| **Step Functions** | runs every step in order, with retries | Standard workflow, Distributed Map with 2 items at a time | `infra/pipeline.asl.json` |
| **EventBridge Scheduler** | starts the state machine once a day | optional, off by default, 09:00 Brussels time | `infra/template.yaml` |
| **EC2** | runs Neo4j and the API in Docker | `t3.medium`, Amazon Linux 2023, 20 GB encrypted gp3, IMDSv2 only | `infra/template.yaml`, `infra/host.sh` |
| **Elastic IP** | same address after every lab restart | attached to the EC2 instance | `infra/template.yaml` |
| **Security group** | firewall of the EC2 instance | ports 22, 7474, 7687 and 8000, from one IP address (/32); port 443 is open, see below | `infra/template.yaml` |
| **Systems Manager Parameter Store** | Etherscan API key and Neo4j password | `SecureString` parameters | step 2 below |
| **Systems Manager Run Command** | runs scripts on the EC2 instance without SSH | `AWS-RunShellScript` | `infra/pipeline.asl.json`, `infra/deploy.sh` |
| **CloudFormation** | creates and updates the resources above | stack `bybit-trace` | `infra/template.yaml` |
| **IAM** | permissions | the lab's own `LabRole` and `LabInstanceProfile`; the lab does not allow new roles | `infra/template.yaml` |
| **CloudWatch Logs** | output of the Lambda functions | created by Lambda | – |

Costs to watch: the EC2 instance while it runs, its disk, and the Elastic IP, which costs money even while the instance is stopped.

## Deploy

Needs the AWS CLI, with the Learner Lab credentials in `~/.aws/credentials`.

1. Start the Learner Lab and copy its AWS CLI credentials.
2. Store the two secrets once. The commands ask for the value, so it does not end up in your shell history:

   ```bash
   read -rs "V?Etherscan key: " && aws ssm put-parameter --region us-east-1 --type SecureString --name /bybit-trace/etherscan-api-key --value "$V"; unset V
   read -rs "V?Neo4j password (8+ characters): " && aws ssm put-parameter --region us-east-1 --type SecureString --name /bybit-trace/neo4j-password --value "$V"; unset V
   ```

   These are for zsh. In bash, use `read -rsp "Etherscan key: " V`.
3. Choose an ending for the S3 bucket names, which must be unique worldwide. Only once:

   ```bash
   echo 'SUFFIX=your-own-ending' > .env
   ```
4. Deploy. Run it again after a code change or when your IP address changes:

   ```bash
   infra/deploy.sh
   ```

   To limit the crawl: `MAX_HOP=1 MIN_ETH=1 infra/deploy.sh`. Without them, every deploy sets the defaults: 6 hops, transfers of at least 1 ETH.

   The last line shows the https address of the website. For https, [Caddy](https://caddyserver.com) runs in front of the API, with a free Let's Encrypt certificate for `<ip-with-dashes>.sslip.io`. Port 443 is open to everyone for the certificate check, but Caddy gives data only to your IP address. If there is no certificate after 5 minutes, the website uses the http address of the API, and only the http website works.

5. Start `bybit-trace-pipeline` in the Step Functions console.
6. To add the daily schedule: `DAILY_SCHEDULE=yes infra/deploy.sh`.

## Tests

Needs [uv](https://docs.astral.sh/uv/). AWS is replaced by [moto](https://docs.getmoto.org/), so no account is needed.

```bash
uv run pytest
```

The graph test needs an empty Neo4j and is skipped without one. **It deletes everything in the database it connects to.**

```bash
docker run -d --rm --name neo4j-test -p 127.0.0.1:17687:7687 -e NEO4J_AUTH=neo4j/testpassword \
  -e NEO4J_PLUGINS='["graph-data-science"]' neo4j:5-community
TEST_NEO4J_URI=bolt://localhost:17687 uv run pytest tests/test_graph_api.py
```

## Data sources in this repository

| File | Source |
|---|---|
| `data/fbi_psa_250226_eth_addresses.txt` | [FBI announcement I-022625-PSA](https://www.ic3.gov/PSA/2025/PSA250226) |
| `data/known_services.csv` | Exchange wallets. The `source` column gives the origin of each row: Etherscan address pages, or the Etherscan labels collected in [eth-labels](https://github.com/dawsbot/eth-labels) (September 2026) and [etherscan-labels](https://github.com/brianleect/etherscan-labels) (October 2023) |
