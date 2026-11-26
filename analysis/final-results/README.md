# Final Experimental Results and Evidence


This directory contains the frozen analysis dataset for 80 completed formal trials (pinned to repository commit 78a1969446c90c44f0eb8cf3169b6086f8bee116). It brings together the selected results, reproduced statistics, evidence hashes, and documented limitations, while keeping the original measurements and earlier provisional files unchanged.

- 80 selected trial IDs, including retry suffixes: 40 baseline and 40 GitOps.
- Ten scenario, dataset and approach groups.
- Source identities and SHA-256 hashes for 3068 audited files.
- The retained exclusion inventory and monitoring coverage records.
- Recovery-point gaps for 20 worker-reboot rows, populated from verified loss records. Both gap columns were populated, giving 40 additional values. Recovery durations and record-loss counts were unchanged.


# Analysis files

File	                          Purpose

selected-results.csv	          Fixed trial selection and individual results
recovery-statistics.csv	          Reproduced descriptive statistics
trial-provenance.json	          Links between trials and source evidence
evidence-inventory.csv	          Source paths, Git blob identities and hashes
monitoring-coverage.csv	          Monitoring export statuses and missing series
derived-field-changes.json	      Provenance of populated gap values
audit-results.json	              Detailed audit findings
manifest.json	                  Snapshot identity, scope and artifact hashes
checksums.sha256	              Package file checksums


Use the selected results and statistics in this directory for report tables and figures. Earlier analysis directories remain as historical inputs

# Hash convention

Source hashes are based on the exact files stored at the pinned Git commit. If you check out the repo on Windows, your local copies might show different hashes because Git can automatically convert line endings.

The historical_summary_sha256 column keeps the hashes from earlier summaries. Also, seven of the CloudWatch JSON files are saved in UTF-16 LE with a byte-order mark (BOM), so their hashes are calculated directly from those original bytes.

Any new files created for this analysis use UTF-8 encoding and LF line endings. If you edit any of these files, make sure to update their manifest entries and checksums too, just leave the original evidence hashes untouched.

Limitations
• In four trials, the configuration checks were timestamped slightly before the observer confirmed recovery. Those checks ran separately from recovery timing, and the extra write/read tests ran afterwards.
• Prometheus health exports missed six brief Service outages that the observer did catch.
• Nine full-cluster trials are missing data points in some replacement-instance CloudWatch series (including their committed rechecks). Those missing samples were not counted as zero.
• Forty Service/Deployment results have blank unacknowledged-attempt summary fields. Those numbers just were not recorded in the summaries, they do not mean zero attempts happened.
• The exclusion inventory lists 41 S3 prefixes. Since those prefixes do not tell us the exact number of attempted runs, no overall success rate was calculated.
• This analysis only uses evidence from the pinned repository commit, any newer files stored locally or in S3 are left out.
• The audit checked the saved verification results, file provenance, and acknowledgement logs, though it did not independently restore the SQLite backups or rerun the full database comparisons.

# Verification

Check the snapshot files:
python .\verify_freeze.py

The verifier only reads files and Git objects; it never modifies the repository or infrastructure. The pinned commit needs to be available locally, and source checks run via git cat-file --batch so working-tree line-ending conversions do not affect the hashes.

# Versioning

Leave this snapshot unchanged. Put any future revisions in a separately versioned directory along with updated hashes and a summary of what changed. Freezing the dataset simply locks the record in place—it does not eliminate methodological limitations or prove that every past attempt succeeded.
