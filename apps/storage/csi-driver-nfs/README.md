# Dynamic NFS volumes (csi-driver-nfs → TrueNAS)

**Use this for every new app.** The ~33 existing static PVs (`storageClassName: nfs`, hand-made datasets/shares)
keep working and are not touched.

## New app: just write a PVC
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: myapp-data
  namespace: myapp
spec:
  accessModes: [ReadWriteMany]
  storageClassName: nfs-dynamic
  resources:
    requests:
      storage: 5Gi        # informational only: NFS has no per-volume quota
```
The directory `/mnt/ssd120/k8s/<namespace>-<pvc-name>/` is created on TrueNAS automatically
(`myapp-myapp-data` in this example). Nothing to create on TrueNAS or in the cluster beforehand.

## What exists
| Where | What |
|-------|------|
| TrueNAS | dataset `ssd120/k8s`, NFS share id 67 (`/mnt/ssd120/k8s`, nodes .191/.192/.193, `no_root_squash`) |
| TrueNAS | periodic snapshot task id 31: `ssd120/k8s`, recursive, hourly, kept 1 week (empty snapshots skipped) |
| Cluster | `csi-driver-nfs` chart 4.13.6 in `kube-system` (`values.yaml`), StorageClass `nfs-dynamic` (`storageclass.yaml`) |
| Kopia | `/backups/k8s` (PV `kopia-k8s-nfs`), source `/backups/k8s`, daily at 05:30 UTC → B2, global retention policy |

## Behaviour to know
- `reclaimPolicy: Retain` + `onDelete: retain`: deleting a PVC/PV **never deletes the data**. The directory stays on
  TrueNAS; clean it up by hand if you really want it gone.
- Directories are created `0777` by root; the share root is also `0777` (the driver applies `mountPermissions` to it).
  Access is limited by the share's host list (the 3 nodes).
- Not ZFS datasets: no per-app quota or per-app `zfs rollback`. Rollback = ZFS snapshot of the whole share
  (`/mnt/ssd120/k8s/.zfs/snapshot/...` on TrueNAS) or a Kopia restore of just that app's folder.
- Kopia reads live files. For databases (SQLite/Postgres/Redis) stop the app or dump first, or the snapshot may be
  inconsistent. It runs as uid 1000, so files an app creates with mode 600 for another uid will show as read errors.
- Pool `ssd120` is small (~37 GB free at setup time); dynamic volumes share it with `ssd120/apps`.

## Per-app Kopia schedule / retention
Every app directory is picked up by the parent source. To give one app its own policy:
`kopia policy set /backups/k8s/<namespace>-<pvc> --keep-daily=14` (exec into the kopia pod).

## Restore a single app from Kopia
`kopia snapshot list /backups/k8s`, then `kopia restore <snapshot-id>/<namespace>-<pvc> /some/target`.

## Leftovers from setup testing
PV `pvc-1178c564-…` (Released) and directory `default-csi-nfs-test/` on TrueNAS from the install test were left in
place on purpose (nothing was deleted). Remove them manually when convenient.
