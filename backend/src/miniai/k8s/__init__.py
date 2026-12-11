"""Kubernetes backend: tasks run as batch/v1 Jobs.

Files by step (docs/steps/README.md):

* STEP 2  job.py       Task -> Job manifest (nvidia.com/gpu limit, labels, annotations)
* STEP 3  informer.py  list + watch cache (resourceVersion resume, 410 -> relist)
          status.py    Job/Pod/Node -> QUEUED / RUNNING / COMPLETED / CANCELED / FAILED
* STEP 4  kueue.py     Kueue queue label, priority class, TAS annotation, queue reasons
* 2-4     manager.py   create / list / complete / cancel, three queue modes
"""

from .job import QueueMode, build_job
from .manager import KubernetesResourceManager
from .status import task_from_job

__all__ = ["KubernetesResourceManager", "QueueMode", "build_job", "task_from_job"]
