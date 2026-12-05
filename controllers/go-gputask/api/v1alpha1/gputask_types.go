/*
Copyright 2026.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package v1alpha1

import (
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
)

// GPUTaskPhase is a coarse, human-facing summary of a GPUTask. The same values
// as the platform's task status (see backend/src/miniai/core/models.py).
// +kubebuilder:validation:Enum=Queued;Running;Completed;Failed
type GPUTaskPhase string

const (
	PhaseQueued    GPUTaskPhase = "Queued"
	PhaseRunning   GPUTaskPhase = "Running"
	PhaseCompleted GPUTaskPhase = "Completed"
	PhaseFailed    GPUTaskPhase = "Failed"
)

// GPUTaskSpec is the desired state: "run this workload on N GPUs of one node".
// The whole spec is immutable; to change a task, delete and recreate it (like Jobs).
// +kubebuilder:validation:XValidation:rule="self == oldSelf",message="spec is immutable"
type GPUTaskSpec struct {
	// gpus is the number of nvidia.com/gpu the task needs, all on ONE node.
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=8
	// +required
	GPUs int32 `json:"gpus"`

	// priority: higher runs first among queued tasks (used by Kueue via
	// WorkloadPriorityClass in a real cluster; informational otherwise).
	// +kubebuilder:validation:Minimum=0
	// +kubebuilder:validation:Maximum=100
	// +kubebuilder:default=0
	// +optional
	Priority int32 `json:"priority,omitempty"`

	// image to run. Defaults to a placeholder because the simulator runs nothing.
	// +kubebuilder:default="busybox:1.36"
	// +optional
	Image string `json:"image,omitempty"`

	// durationSeconds: simulated run time (KWOK stage). Omit to run until done.
	// +kubebuilder:validation:Minimum=1
	// +optional
	DurationSeconds *int32 `json:"durationSeconds,omitempty"`

	// queueName: if set, the Job is submitted suspended to this Kueue LocalQueue
	// and Kueue decides when it may start. If empty, kube-scheduler alone decides.
	// +optional
	QueueName string `json:"queueName,omitempty"`
}

// GPUTaskStatus is the observed state, derived from the owned Job and its Pod.
type GPUTaskStatus struct {
	// +optional
	Phase GPUTaskPhase `json:"phase,omitempty"`
	// node the task's pod is bound to.
	// +optional
	Node string `json:"node,omitempty"`
	// jobName of the owned batch/v1 Job.
	// +optional
	JobName string `json:"jobName,omitempty"`
	// reason explains the phase, e.g. why the task is still queued.
	// +optional
	Reason string `json:"reason,omitempty"`
	// +optional
	StartTime *metav1.Time `json:"startTime,omitempty"`
	// +optional
	CompletionTime *metav1.Time `json:"completionTime,omitempty"`
	// observedGeneration is the spec generation this status was computed from.
	// +optional
	ObservedGeneration int64 `json:"observedGeneration,omitempty"`

	// conditions: "Admitted" (has the Job been allowed to start) and "Finished".
	// +listType=map
	// +listMapKey=type
	// +optional
	Conditions []metav1.Condition `json:"conditions,omitempty"`
}

// +kubebuilder:object:root=true
// +kubebuilder:subresource:status
// +kubebuilder:resource:shortName=gt
// +kubebuilder:printcolumn:name="GPUs",type=integer,JSONPath=`.spec.gpus`
// +kubebuilder:printcolumn:name="Phase",type=string,JSONPath=`.status.phase`
// +kubebuilder:printcolumn:name="Node",type=string,JSONPath=`.status.node`
// +kubebuilder:printcolumn:name="Reason",type=string,JSONPath=`.status.reason`,priority=1
// +kubebuilder:printcolumn:name="Age",type=date,JSONPath=`.metadata.creationTimestamp`

// GPUTask is the Schema for the gputasks API
type GPUTask struct {
	metav1.TypeMeta `json:",inline"`

	// metadata is a standard object metadata
	// +optional
	metav1.ObjectMeta `json:"metadata,omitzero"`

	// spec defines the desired state of GPUTask
	// +required
	Spec GPUTaskSpec `json:"spec"`

	// status defines the observed state of GPUTask
	// +optional
	Status GPUTaskStatus `json:"status,omitzero"`
}

// +kubebuilder:object:root=true

// GPUTaskList contains a list of GPUTask
type GPUTaskList struct {
	metav1.TypeMeta `json:",inline"`
	metav1.ListMeta `json:"metadata,omitzero"`
	Items           []GPUTask `json:"items"`
}

func init() {
	SchemeBuilder.Register(func(s *runtime.Scheme) error {
		s.AddKnownTypes(SchemeGroupVersion, &GPUTask{}, &GPUTaskList{})
		return nil
	})
}
