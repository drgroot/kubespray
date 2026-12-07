# narr-trigger

The trigger stores retry counts on Radarr movies and Sonarr series with tags such
as `narr-search-7-i4` (seven submitted searches, four configured indexers on the
last submission). When an item reaches 100% under the existing completion
rules, the trigger removes its retry tags. Removing the tag also resets the
counter if the item later needs another search.

## Carry over existing retry counts

Run the one-time migration before applying the Helm change that removes the
trigger PVC. Stop the old cron job first. Use the previous image with its
existing environment and PVC at `/config`, and mount this source directory
at `/migration`. From `/migration`, run:

```sh
python -m tools.migrate_history radarr /usr/src/app/src/table.py
python -m tools.migrate_history sonarr /usr/src/app/src/table.py
```

Run the command for each configured app. The migration copies retry state for
incomplete titles without a state tag and can be rerun. If you skip it,
untagged titles begin with zero submissions. The new cron job needs no PVC.
