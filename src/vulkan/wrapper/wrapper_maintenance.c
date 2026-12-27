/* SPDX-License-Identifier: MIT
 * Optional DXVK/vkd3d translation for Qualcomm Vulkan 1.3. Only replace
 * entries on the affected device, leaving native core/KHR aliases alone.
 */
#include <stdlib.h>
#include <string.h>
#include "wrapper_private.h"
#include "wrapper_entrypoints.h"
#include "wrapper_log.h"
#include "vk_enum_to_str.h"
#include "vk_util.h"

/* One lifetime for all copies and temporary shader modules of a call. */
struct scratch {
   struct scratch *next;
   VkShaderModule module;
   max_align_t data[];
};

static void *
alloc_copy(struct scratch **list, const void *src, size_t count, size_t size)
{
   if (count > (SIZE_MAX - sizeof(struct scratch)) / size)
      return NULL;
   struct scratch *s = malloc(sizeof(*s) + count * size);
   if (!s)
      return NULL;
   s->next = *list;
   s->module = VK_NULL_HANDLE;
   *list = s;
   return memcpy(s->data, src, count * size);
}

static void
release_copies(struct wrapper_device *d, struct scratch *list)
{
   while (list) {
      struct scratch *s = list;
      list = s->next;
      if (s->module)
         d->dispatch_table.DestroyShaderModule(d->dispatch_handle, s->module, NULL);
      free(s);
   }
}

/* Copy only the prefix up to the removed node. Never edit caller memory. */
static VkResult
without_node(struct scratch **list, const void **chain, const void *node)
{
   const VkBaseInStructure *p = *chain;
   VkBaseInStructure *prev = NULL;
   for (; p && p != node; p = p->pNext) {
      size_t bytes = vk_structure_type_size_or_zero(p);
      if (!bytes)
         return VK_ERROR_FEATURE_NOT_PRESENT;
      VkBaseInStructure *copy = alloc_copy(list, p, 1, bytes);
      if (!copy)
         return VK_ERROR_OUT_OF_HOST_MEMORY;
      if (prev)
         prev->pNext = copy;
      else
         *chain = copy;
      prev = copy;
   }
   if (!p)
      return VK_ERROR_INITIALIZATION_FAILED;
   if (prev)
      prev->pNext = p->pNext;
   else
      *chain = p->pNext;
   return VK_SUCCESS;
}

static VkResult
lower_usage(struct scratch **list, const void **chain, VkBufferUsageFlags *usage)
{
   const VkBufferUsageFlags2CreateInfo *u =
      vk_find_struct_const(*chain, BUFFER_USAGE_FLAGS_2_CREATE_INFO);
   if (!u)
      return VK_SUCCESS;
   if (u->usage > UINT32_MAX)
      return VK_ERROR_FEATURE_NOT_PRESENT;
   if (usage)
      *usage = (VkBufferUsageFlags)u->usage;
   return without_node(list, chain, u);
}

static VKAPI_ATTR VkResult VKAPI_CALL
m5_buffer(VkDevice dev, const VkBufferCreateInfo *info,
          const VkAllocationCallbacks *alloc, VkBuffer *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   VkBufferCreateInfo ci = *info;
   struct scratch *list = NULL;
   VkResult res = lower_usage(&list, &ci.pNext, &ci.usage);
   if (res == VK_SUCCESS)
      res = wrapper_CreateBuffer(dev, &ci, alloc, out);
   release_copies(d, list);
   return res;
}

static VKAPI_ATTR VkResult VKAPI_CALL
m5_view(VkDevice dev, const VkBufferViewCreateInfo *info,
        const VkAllocationCallbacks *alloc, VkBufferView *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   VkBufferViewCreateInfo ci = *info;
   struct scratch *list = NULL;
   VkResult res = lower_usage(&list, &ci.pNext, NULL);
   if (res == VK_SUCCESS)
      res = d->dispatch_table.CreateBufferView(d->dispatch_handle, &ci, alloc, out);
   release_copies(d, list);
   return res;
}

static VKAPI_ATTR void VKAPI_CALL
m5_requirements(VkDevice dev, const VkDeviceBufferMemoryRequirements *info,
                VkMemoryRequirements2 *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   VkBufferCreateInfo ci = *info->pCreateInfo;
   VkDeviceBufferMemoryRequirements query = *info;
   query.pCreateInfo = &ci;
   struct scratch *list = NULL;
   if (lower_usage(&list, &ci.pNext, &ci.usage) == VK_SUCCESS)
      d->dispatch_table.GetDeviceBufferMemoryRequirements(d->dispatch_handle, &query, out);
   else
      out->memoryRequirements = (VkMemoryRequirements){.alignment = 1};
   release_copies(d, list);
}

static VkResult
lower_flags(struct scratch **list, const void **chain, VkPipelineCreateFlags *flags)
{
   const VkPipelineCreateFlags2CreateInfo *f =
      vk_find_struct_const(*chain, PIPELINE_CREATE_FLAGS_2_CREATE_INFO);
   if (!f)
      return VK_SUCCESS;
   if (f->flags > UINT32_MAX)
      return VK_ERROR_FEATURE_NOT_PRESENT;
   *flags = (VkPipelineCreateFlags)f->flags;
   return without_node(list, chain, f);
}

static VkResult
lower_stage(VkDevice dev, struct scratch **list, VkPipelineShaderStageCreateInfo *stage)
{
   if (stage->module)
      return VK_SUCCESS;
   const VkShaderModuleCreateInfo *module =
      vk_find_struct_const(stage->pNext, SHADER_MODULE_CREATE_INFO);
   if (!module)
      return VK_SUCCESS;
   VkShaderModuleCreateInfo ci = *module;
   ci.pNext = NULL;
   VkResult res = without_node(list, &stage->pNext, module);
   if (res != VK_SUCCESS)
      return res;
   struct scratch *owner = calloc(1, sizeof(*owner));
   if (!owner)
      return VK_ERROR_OUT_OF_HOST_MEMORY;
   owner->next = *list;
   *list = owner;
   res = wrapper_CreateShaderModule(dev, &ci, NULL, &stage->module);
   if (res == VK_SUCCESS)
      owner->module = stage->module;
   return res;
}

static VKAPI_ATTR VkResult VKAPI_CALL
m5_graphics(VkDevice dev, VkPipelineCache cache, uint32_t count,
            const VkGraphicsPipelineCreateInfo *infos,
            const VkAllocationCallbacks *alloc, VkPipeline *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   struct scratch *list = NULL;
   VkGraphicsPipelineCreateInfo *ci = alloc_copy(&list, infos, count, sizeof(*ci));
   VkResult res = ci ? VK_SUCCESS : VK_ERROR_OUT_OF_HOST_MEMORY;
   for (uint32_t i = 0; i < count && res == VK_SUCCESS; ++i) {
      res = lower_flags(&list, &ci[i].pNext, &ci[i].flags);
      if (res != VK_SUCCESS || !ci[i].stageCount)
         continue;
      VkPipelineShaderStageCreateInfo *stages = NULL;
      for (uint32_t j = 0; j < ci[i].stageCount && res == VK_SUCCESS; ++j) {
         if (ci[i].pStages[j].module)
            continue;
         if (!stages) {
            stages = alloc_copy(&list, ci[i].pStages, ci[i].stageCount, sizeof(*stages));
            if (!stages) {
               res = VK_ERROR_OUT_OF_HOST_MEMORY;
               break;
            }
            ci[i].pStages = stages;
         }
         res = lower_stage(dev, &list, &stages[j]);
      }
   }
   if (res == VK_SUCCESS)
      res = wrapper_CreateGraphicsPipelines(dev, cache, count, ci, alloc, out);
   else
      memset(out, 0, count * sizeof(*out));
   release_copies(d, list);
   return res;
}

static VKAPI_ATTR VkResult VKAPI_CALL
m5_compute(VkDevice dev, VkPipelineCache cache, uint32_t count,
           const VkComputePipelineCreateInfo *infos,
           const VkAllocationCallbacks *alloc, VkPipeline *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   struct scratch *list = NULL;
   VkComputePipelineCreateInfo *ci = alloc_copy(&list, infos, count, sizeof(*ci));
   VkResult res = ci ? VK_SUCCESS : VK_ERROR_OUT_OF_HOST_MEMORY;
   for (uint32_t i = 0; i < count && res == VK_SUCCESS; ++i) {
      res = lower_flags(&list, &ci[i].pNext, &ci[i].flags);
      if (res == VK_SUCCESS)
         res = lower_stage(dev, &list, &ci[i].stage);
   }
   if (res == VK_SUCCESS)
      res = wrapper_CreateComputePipelines(dev, cache, count, ci, alloc, out);
   else
      memset(out, 0, count * sizeof(*out));
   release_copies(d, list);
   return res;
}

static VKAPI_ATTR void VKAPI_CALL
m5_granularity(VkDevice dev, const VkRenderingAreaInfo *info, VkExtent2D *out)
{
   *out = (VkExtent2D){1, 1};
}

static VKAPI_ATTR void VKAPI_CALL
m5_layout(VkDevice dev, VkImage image, const VkImageSubresource2 *sub,
          VkSubresourceLayout2 *out)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   if (d->dispatch_table.GetImageSubresourceLayout2EXT &&
       (d->vk.enabled_extensions.EXT_image_compression_control ||
        d->vk.enabled_extensions.EXT_host_image_copy))
      d->dispatch_table.GetImageSubresourceLayout2EXT(d->dispatch_handle, image, sub, out);
   else
      d->dispatch_table.GetImageSubresourceLayout(d->dispatch_handle, image,
                                                   &sub->imageSubresource,
                                                   &out->subresourceLayout);
}

static VKAPI_ATTR void VKAPI_CALL
m5_device_layout(VkDevice dev, const VkDeviceImageSubresourceInfo *info,
                 VkSubresourceLayout2 *out)
{
   VkImage image;
   VkResult res = wrapper_CreateImage(dev, info->pCreateInfo, NULL, &image);
   if (res == VK_SUCCESS) {
      m5_layout(dev, image, info->pSubresource, out);
      wrapper_DestroyImage(dev, image, NULL);
   } else {
      out->subresourceLayout = (VkSubresourceLayout){0};
      WRAPPER_LOG(error, "Temporary layout query image failed (%d)", res);
   }
}

/* Split only batches with per-bind status. Preserve the existing buffer
 * bookkeeping and never forward VkBindMemoryStatus to an older ICD. */
static VKAPI_ATTR VkResult VKAPI_CALL
m6_bind_buffers(VkDevice dev, uint32_t count, const VkBindBufferMemoryInfo *infos)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   uint32_t first = 0;
   while (first < count && !vk_find_struct_const(infos[first].pNext, BIND_MEMORY_STATUS))
      first++;
   if (first == count)
      return wrapper_BindBufferMemory2(dev, count, infos);

   VkResult result = VK_SUCCESS;
   for (uint32_t i = 0; i < count; ++i) {
      VkBindBufferMemoryInfo info = infos[i];
      const VkBindMemoryStatus *status = vk_find_struct_const(info.pNext, BIND_MEMORY_STATUS);
      struct scratch *list = NULL;
      VkResult res = status ? without_node(&list, &info.pNext, status) : VK_SUCCESS;
      if (res == VK_SUCCESS)
         res = wrapper_BindBufferMemory2(dev, 1, &info);
      release_copies(d, list);
      if (status)
         *status->pResult = res;
      if (res != VK_SUCCESS && (result == VK_SUCCESS || res == VK_ERROR_DEVICE_LOST))
         result = res;
   }
   return wrapper_trace_result(result, "vkBindBufferMemory2");
}

static VKAPI_ATTR VkResult VKAPI_CALL
m6_bind_images(VkDevice dev, uint32_t count, const VkBindImageMemoryInfo *infos)
{
   VK_FROM_HANDLE(wrapper_device, d, dev);
   uint32_t first = 0;
   while (first < count && !vk_find_struct_const(infos[first].pNext, BIND_MEMORY_STATUS))
      first++;
   if (first == count)
      return d->dispatch_table.BindImageMemory2(d->dispatch_handle, count, infos);

   /* Disjoint images must bind all planes together, even if interleaved. */
   VkResult result = VK_SUCCESS;
   for (uint32_t i = 0; i < count; ++i) {
      const bool planar = vk_find_struct_const(infos[i].pNext, BIND_IMAGE_PLANE_MEMORY_INFO);
      if (planar) {
         bool seen = false;
         for (uint32_t j = 0; j < i; ++j)
            seen |= infos[j].image == infos[i].image;
         if (seen)
            continue;
      }
      VkBindImageMemoryInfo group[4];
      const VkBindMemoryStatus *status[4];
      struct scratch *list = NULL;
      VkResult res = VK_SUCCESS;
      uint32_t n = 0;
      for (uint32_t j = i; j < (planar ? count : i + 1); ++j) {
         if (infos[j].image != infos[i].image)
            continue;
         if (n == 4) {
            res = VK_ERROR_FEATURE_NOT_PRESENT;
            break;
         }
         group[n] = infos[j];
         status[n] = vk_find_struct_const(infos[j].pNext, BIND_MEMORY_STATUS);
         if (status[n] && res == VK_SUCCESS)
            res = without_node(&list, &group[n].pNext, status[n]);
         n++;
      }
      if (res == VK_SUCCESS)
         res = d->dispatch_table.BindImageMemory2(d->dispatch_handle, n, group);
      release_copies(d, list);
      for (uint32_t j = 0; j < n; ++j)
         if (status[j])
            *status[j]->pResult = res;
      if (res != VK_SUCCESS && (result == VK_SUCCESS || res == VK_ERROR_DEVICE_LOST))
         result = res;
   }
   return wrapper_trace_result(result, "vkBindImageMemory2");
}

static unsigned
stage_points(VkShaderStageFlags stages, bool ray, VkPipelineBindPoint points[3])
{
   unsigned n = 0;
   if (stages & (VK_SHADER_STAGE_ALL_GRAPHICS | VK_SHADER_STAGE_TASK_BIT_EXT |
                 VK_SHADER_STAGE_MESH_BIT_EXT))
      points[n++] = VK_PIPELINE_BIND_POINT_GRAPHICS;
   if (stages & VK_SHADER_STAGE_COMPUTE_BIT)
      points[n++] = VK_PIPELINE_BIND_POINT_COMPUTE;
   if (ray && (stages & (VK_SHADER_STAGE_RAYGEN_BIT_KHR | VK_SHADER_STAGE_MISS_BIT_KHR |
                         VK_SHADER_STAGE_ANY_HIT_BIT_KHR | VK_SHADER_STAGE_CLOSEST_HIT_BIT_KHR |
                         VK_SHADER_STAGE_INTERSECTION_BIT_KHR | VK_SHADER_STAGE_CALLABLE_BIT_KHR)))
      points[n++] = VK_PIPELINE_BIND_POINT_RAY_TRACING_KHR;
   return n;
}

#define M6_POINTS(w, info) \
   VkPipelineBindPoint points[3]; \
   unsigned n = stage_points(info->stageFlags, \
      w->device->vk.enabled_extensions.KHR_ray_tracing_pipeline, points); \
   for (unsigned i = 0; i < n; ++i)

static VKAPI_ATTR void VKAPI_CALL
m6_sets(VkCommandBuffer cb, const VkBindDescriptorSetsInfo *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   M6_POINTS(w, info)
      w->device->dispatch_table.CmdBindDescriptorSets(
         w->dispatch_handle, points[i], info->layout, info->firstSet,
         info->descriptorSetCount, info->pDescriptorSets,
         info->dynamicOffsetCount, info->pDynamicOffsets);
}

static VKAPI_ATTR void VKAPI_CALL
m6_constants(VkCommandBuffer cb, const VkPushConstantsInfo *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   w->device->dispatch_table.CmdPushConstants(w->dispatch_handle, info->layout,
      info->stageFlags, info->offset, info->size, info->pValues);
}

static VKAPI_ATTR void VKAPI_CALL
m6_push(VkCommandBuffer cb, const VkPushDescriptorSetInfo *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   M6_POINTS(w, info)
      w->device->dispatch_table.CmdPushDescriptorSet(w->dispatch_handle, points[i],
         info->layout, info->set, info->descriptorWriteCount, info->pDescriptorWrites);
}

static VKAPI_ATTR void VKAPI_CALL
m6_template(VkCommandBuffer cb, const VkPushDescriptorSetWithTemplateInfo *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   w->device->dispatch_table.CmdPushDescriptorSetWithTemplate(
      w->dispatch_handle, info->descriptorUpdateTemplate, info->layout, info->set, info->pData);
}

static VKAPI_ATTR void VKAPI_CALL
m6_offsets(VkCommandBuffer cb, const VkSetDescriptorBufferOffsetsInfoEXT *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   M6_POINTS(w, info)
      w->device->dispatch_table.CmdSetDescriptorBufferOffsetsEXT(w->dispatch_handle,
         points[i], info->layout, info->firstSet, info->setCount,
         info->pBufferIndices, info->pOffsets);
}

static VKAPI_ATTR void VKAPI_CALL
m6_samplers(VkCommandBuffer cb, const VkBindDescriptorBufferEmbeddedSamplersInfoEXT *info)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   M6_POINTS(w, info)
      w->device->dispatch_table.CmdBindDescriptorBufferEmbeddedSamplersEXT(
         w->dispatch_handle, points[i], info->layout, info->set);
}
#undef M6_POINTS

/* Legacy index binding has no size parameter. Track explicit ranges for
 * direct draws. Indirect arguments live in GPU memory and cannot be clamped
 * at record time. A null binding uses a device-owned zero-filled buffer. */
#define ZERO_BYTES (4u * 1024u * 1024u)

static VkResult
make_zero_buffer(struct wrapper_device *d)
{
   const struct vk_device_dispatch_table *dt = &d->dispatch_table;
   VkDevice dev = d->dispatch_handle;
   const VkBufferCreateInfo ci = {
      .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
      .size = ZERO_BYTES, .usage = VK_BUFFER_USAGE_INDEX_BUFFER_BIT,
   };
   VkBuffer buffer;
   VkResult res = dt->CreateBuffer(dev, &ci, NULL, &buffer);
   if (res != VK_SUCCESS)
      return res;
   d->zero_indices = buffer;
   VkMemoryRequirements req;
   dt->GetBufferMemoryRequirements(dev, buffer, &req);
   const VkPhysicalDeviceMemoryProperties *mp = &d->physical->memory_properties;
   uint32_t type = 0;
   while (type < mp->memoryTypeCount &&
          (!(req.memoryTypeBits & (1u << type)) ||
           !(mp->memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT)))
      ++type;
   if (type == mp->memoryTypeCount)
      return VK_ERROR_FEATURE_NOT_PRESENT;
   const VkMemoryAllocateInfo ai = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = req.size, .memoryTypeIndex = type,
   };
   VkDeviceMemory memory;
   res = dt->AllocateMemory(dev, &ai, NULL, &memory);
   if (res != VK_SUCCESS)
      return res;
   d->zero_memory = memory;
   res = dt->BindBufferMemory(dev, buffer, memory, 0);
   if (res != VK_SUCCESS)
      return res;
   void *data;
   res = dt->MapMemory(dev, memory, 0, VK_WHOLE_SIZE, 0, &data);
   if (res != VK_SUCCESS)
      return res;
   memset(data, 0, ZERO_BYTES);
   if (!(mp->memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)) {
      const VkMappedMemoryRange range = {
         .sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE,
         .memory = memory, .size = VK_WHOLE_SIZE,
      };
      res = dt->FlushMappedMemoryRanges(dev, 1, &range);
   }
   dt->UnmapMemory(dev, memory);
   return res;
}

static VKAPI_ATTR void VKAPI_CALL
bind_index2(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize offset,
            VkDeviceSize size, VkIndexType type)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   struct wrapper_device *d = w->device;
   w->zero_bound = !buffer && d->zero_indices;
   w->index_limit = UINT64_MAX;
   if (w->zero_bound) {
      buffer = d->zero_indices;
      offset = 0;
      size = ZERO_BYTES;
   }
   if (!d->physical->emulate_m5) {
      d->dispatch_table.CmdBindIndexBuffer2(w->dispatch_handle, buffer, offset, size, type);
   } else {
      d->dispatch_table.CmdBindIndexBuffer(w->dispatch_handle, buffer, offset, type);
   }
   if (size != VK_WHOLE_SIZE && (w->zero_bound || d->physical->emulate_m5)) {
      unsigned stride = type == VK_INDEX_TYPE_UINT32 ? 4 : type == VK_INDEX_TYPE_UINT16 ? 2 : 1;
      w->index_limit = size / stride;
   }
}

static VKAPI_ATTR void VKAPI_CALL
bind_index(VkCommandBuffer cb, VkBuffer buffer, VkDeviceSize offset, VkIndexType type)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   if (!buffer && w->device->zero_indices) {
      w->zero_bound = true;
      unsigned stride = type == VK_INDEX_TYPE_UINT32 ? 4 : type == VK_INDEX_TYPE_UINT16 ? 2 : 1;
      w->index_limit = ZERO_BYTES / stride;
      buffer = w->device->zero_indices;
      offset = 0;
   } else {
      w->zero_bound = false;
      w->index_limit = UINT64_MAX;
   }
   w->device->dispatch_table.CmdBindIndexBuffer(w->dispatch_handle, buffer, offset, type);
}

static VKAPI_ATTR void VKAPI_CALL
draw_indexed(VkCommandBuffer cb, uint32_t count, uint32_t instances,
             uint32_t first, int32_t vertex, uint32_t base)
{
   VK_FROM_HANDLE(wrapper_command_buffer, w, cb);
   if (w->zero_bound)
      first = 0;
   if ((uint64_t)first + count > w->index_limit) {
      WRAPPER_TRACE(RENDERING, "index range clamped first=%u count=%u", first, count);
      if (first >= w->index_limit)
         return;
      count = (uint32_t)(w->index_limit - first);
   }
   WRAPPER_TRACE(RENDERING, "vkCmdDrawIndexed cb=%p count=%u", (void *)cb, count);
   w->device->dispatch_table.CmdDrawIndexed(w->dispatch_handle, count, instances,
                                             first, vertex, base);
}

VkResult
wrapper_maintenance_init(struct wrapper_device *d)
{
   const bool m5 = d->physical->emulate_m5 && d->vk.enabled_extensions.KHR_maintenance5;
   const bool m6 = d->physical->emulate_m6 && d->vk.enabled_extensions.KHR_maintenance6;
   if (!m5 && !m6)
      return VK_SUCCESS;
   struct vk_device_dispatch_table *table = &d->vk.dispatch_table;
   const struct vk_device_extension_table *ext = &d->vk.enabled_extensions;
   const struct vk_device_dispatch_table *dt = &d->dispatch_table;
   if (m5) {
      table->CreateBuffer = m5_buffer;
      table->CreateBufferView = m5_view;
      table->GetDeviceBufferMemoryRequirements = m5_requirements;
      table->CreateGraphicsPipelines = m5_graphics;
      table->CreateComputePipelines = m5_compute;
      table->GetRenderingAreaGranularity = m5_granularity;
      table->GetImageSubresourceLayout2 = m5_layout;
      table->GetDeviceImageSubresourceLayout = m5_device_layout;
   }
   if (m6) {
      if (d->vk.enabled_features.dynamicPipelineLayout)
         return VK_ERROR_FEATURE_NOT_PRESENT;
      if (d->vk.enabled_features.maintenance6) {
         VkResult res = make_zero_buffer(d);
         if (res != VK_SUCCESS)
            return res;
      }
      table->BindBufferMemory2 = m6_bind_buffers;
      table->BindImageMemory2 = m6_bind_images;
      table->CmdBindDescriptorSets2 = m6_sets;
      table->CmdPushConstants2 = m6_constants;
      if (ext->KHR_push_descriptor) {
         if (!dt->CmdPushDescriptorSet || !dt->CmdPushDescriptorSetWithTemplate)
            return VK_ERROR_FEATURE_NOT_PRESENT;
         table->CmdPushDescriptorSet2 = m6_push;
         table->CmdPushDescriptorSetWithTemplate2 = m6_template;
      }
      if (ext->EXT_descriptor_buffer) {
         if (!dt->CmdSetDescriptorBufferOffsetsEXT ||
             !dt->CmdBindDescriptorBufferEmbeddedSamplersEXT)
            return VK_ERROR_FEATURE_NOT_PRESENT;
         table->CmdSetDescriptorBufferOffsets2EXT = m6_offsets;
         table->CmdBindDescriptorBufferEmbeddedSamplers2EXT = m6_samplers;
      }
   }
   if (ext->KHR_maintenance5) {
      if (!m5 && !dt->CmdBindIndexBuffer2)
         return VK_ERROR_FEATURE_NOT_PRESENT;
      table->CmdBindIndexBuffer2 = bind_index2;
   }
   table->CmdBindIndexBuffer = bind_index;
   table->CmdDrawIndexed = draw_indexed;
   WRAPPER_LOG(info, "Device translation active: maintenance5=%d maintenance6=%d", m5, m6);
   return VK_SUCCESS;
}

void
wrapper_maintenance_finish(struct wrapper_device *d)
{
   if (d->zero_indices)
      d->dispatch_table.DestroyBuffer(d->dispatch_handle, d->zero_indices, NULL);
   if (d->zero_memory)
      d->dispatch_table.FreeMemory(d->dispatch_handle, d->zero_memory, NULL);
}
