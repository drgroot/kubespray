# Cognee dataset

Create or reuse a dataset under the account whose token is stored at `input`.

```hcl
name   = "home"
input  = "onprem/vendor/cognee"
output = "onprem/dynamic/dataset-home"
```

The output KV record contains `name`, `id`, and `owner` (the Cognee owner UUID).
Pass `output` to a grant workspace as `dataset_path`. Destroy removes the KV
record and preserves the dataset and its memories in Cognee.
