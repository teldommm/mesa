#!/usr/bin/env python3
"""Compile the entire translation unit against Vulkan callbacks on the host."""
import os
import re
import subprocess
import tempfile
from pathlib import Path
from test_trace_cache import wrapper, root
from test_stage1 import section


def test_maintenance():
    source = (wrapper / 'wrapper_maintenance.c').read_text()
    source = re.sub(r'^#include ".*?"$', '', source, flags=re.M)
    commands = set(re.findall(r'(?:dispatch_table\.|(?:table|dt)->)([A-Z]\w+)', source))
    callbacks = set(re.findall(r'wrapper_([A-Z]\w+)\(', source))
    code = r"""
#include <vulkan/vulkan.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <assert.h>
#include <string.h>
#include <stdio.h>
#define WRAPPER_LOG(...) ((void)0)
#define WRAPPER_TRACE(...) ((void)0)
#define VK_FROM_HANDLE(type, var, h) struct type *var=(struct type *)(h)
#define wrapper_trace_result(result,name) (result)
#define vk_find_struct_const(chain,name) find(chain,VK_STRUCTURE_TYPE_##name)
static const void *find(const void *p, VkStructureType t) {
   for(const VkBaseInStructure *s=p; s; s=s->pNext)
      if(s->sType==t) return s;
   return NULL;
}
static size_t vk_structure_type_size_or_zero(const VkBaseInStructure *p) {
   if (p->sType==VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO)
      return sizeof(VkExternalMemoryBufferCreateInfo);
   return 0;
}
struct vk_device_dispatch_table {
"""
    code += ''.join(f'PFN_vk{x} {x};\n' for x in sorted(commands)) + '};\n'
    code += ''.join(f'static PFN_vk{x} wrapper_{x};\n' for x in sorted(callbacks))
    code += r"""
struct vk_device_extension_table {
   bool KHR_maintenance5, KHR_maintenance6, KHR_push_descriptor,
        EXT_descriptor_buffer, KHR_ray_tracing_pipeline,
        EXT_image_compression_control, EXT_host_image_copy;
};
struct physical {
   bool emulate_m5, emulate_m6;
   VkPhysicalDeviceMemoryProperties memory_properties;
   VkPhysicalDeviceProperties2 properties2;
   VkPhysicalDeviceDriverProperties driver_properties;
   struct vk_device_extension_table base_supported_extensions;
};
struct features {bool maintenance5, maintenance6, dynamicRendering, dynamicPipelineLayout;};
struct wrapper_device {
   struct physical *physical;
   VkDevice dispatch_handle;
   struct vk_device_dispatch_table dispatch_table;
   struct {
      struct vk_device_dispatch_table dispatch_table;
      struct vk_device_extension_table enabled_extensions;
      struct features enabled_features;
   } vk;
   VkBuffer zero_indices;
   VkDeviceMemory zero_memory;
};
struct wrapper_command_buffer {
   struct wrapper_device *device;
   VkCommandBuffer dispatch_handle;
   bool zero_bound;
   uint64_t index_limit;
};
#define engine_is(name,sub) strstr(name,sub)
#define debug_get_bool_option(name,def) ((name)[sizeof(name)-2]=='5'?allow5:allow6)
#define wrapper_apply_device_extension_blacklist(e) ((void)0)
static unsigned modes(uint32_t version, VkDriverId id, const char *engine_name,
                      unsigned native, bool allow5, bool allow6) {
   struct physical physical={0}, *pdevice=&physical;
   physical.properties2.properties.apiVersion=version;
   physical.driver_properties.driverID=id;
   struct vk_device_extension_table visible={.KHR_maintenance5=native&1,.KHR_maintenance6=native&2};
   struct vk_device_extension_table *exts=&visible;
   physical.base_supported_extensions=visible;
   struct features f={.dynamicRendering=true}, *supported_features=&f;
""" + section('wrapper_physical_device.c','   /* Opt-in translation for D3D',
              '   if (!pdevice->base_supported_extensions.KHR_load_store_op_none') + r"""
   return f.maintenance5 | (f.maintenance6 << 1);
}
""" + source + r"""
static int native_calls, binds, set_calls, draws, created, destroyed, image_calls;
static uint32_t draw_count, draw_first;
static VkBuffer last_buffer;
static VkResult bind(VkDevice d,uint32_t n,const VkBindBufferMemoryInfo *infos) {
   assert(n==1 && !infos->pNext);
   return ++binds==2 ? VK_ERROR_OUT_OF_DEVICE_MEMORY : VK_SUCCESS;
}
static VkResult image_bind(VkDevice d,uint32_t n,const VkBindImageMemoryInfo *infos) {
   image_calls++;
   for (unsigned i=0;i<n;i++)
      assert(!find(infos[i].pNext,VK_STRUCTURE_TYPE_BIND_MEMORY_STATUS));
   return image_calls==1 ? VK_ERROR_OUT_OF_DEVICE_MEMORY : VK_SUCCESS;
}
static void sets(VkCommandBuffer c,VkPipelineBindPoint p,VkPipelineLayout l,
                 uint32_t first,uint32_t n,const VkDescriptorSet *s,uint32_t off,const uint32_t *o) {
   assert(first==3 && n==1 && off==1 && *o==42);
   set_calls |= 1 << p;
}
static int pushes, pushes_t, constants_calls, offsets_calls, samplers_calls, layouts;
static void constants(VkCommandBuffer c,VkPipelineLayout layout,VkShaderStageFlags stages,
                      uint32_t offset,uint32_t size,const void *values) {
   assert(stages==VK_SHADER_STAGE_COMPUTE_BIT && offset==8 && size==4 &&
          *(const uint32_t *)values==42); constants_calls++;
}
static void push(VkCommandBuffer c,VkPipelineBindPoint point,VkPipelineLayout layout,
                 uint32_t set,uint32_t count,const VkWriteDescriptorSet *writes) {
   assert(point==VK_PIPELINE_BIND_POINT_GRAPHICS && set==1); pushes++;
}
static void push_t(VkCommandBuffer c,VkDescriptorUpdateTemplate t,VkPipelineLayout l,
                   uint32_t set,const void *data) {
   assert(set==2 && *(const uint32_t *)data==42); pushes_t++;
}
static void offsets(VkCommandBuffer c,VkPipelineBindPoint point,VkPipelineLayout l,
                    uint32_t first,uint32_t count,const uint32_t *indices,const VkDeviceSize *o) {
   assert(first==2 && count==1 && *indices==42 && *o==128); offsets_calls++;
}
static void samplers(VkCommandBuffer c,VkPipelineBindPoint point,VkPipelineLayout l,uint32_t set) {
   assert(set==3); samplers_calls++;
}
static void layout(VkDevice dev,VkImage image,const VkImageSubresource *sub,VkSubresourceLayout *out) {
   assert(sub->mipLevel==2); out->rowPitch=1024; layouts++;
}
static void idx(VkCommandBuffer c,VkBuffer b,VkDeviceSize o,VkIndexType t) {last_buffer=b;}
static void idx2(VkCommandBuffer c,VkBuffer b,VkDeviceSize o,VkDeviceSize size,VkIndexType t) {
   native_calls++;last_buffer=b;
}
static void draw(VkCommandBuffer c,uint32_t n,uint32_t k,uint32_t first,int32_t v,uint32_t b) {
   draws++;draw_count=n;draw_first=first;
}
static VkResult module(VkDevice d,const VkShaderModuleCreateInfo *ci,
                       const VkAllocationCallbacks *a,VkShaderModule *out) {
   *out=(VkShaderModule)(uintptr_t)++created; return VK_SUCCESS;
}
static void destroy(VkDevice d,VkShaderModule m,const VkAllocationCallbacks *a) {destroyed++;}
static VkResult compute(VkDevice d,VkPipelineCache c,uint32_t n,const VkComputePipelineCreateInfo *ci,
                        const VkAllocationCallbacks *a,VkPipeline *out) {
   assert(n==1 && ci->flags==2 && !ci->pNext && ci->stage.module && !ci->stage.pNext);
   *out=(VkPipeline)(uintptr_t)1;return VK_SUCCESS;
}
static unsigned char storage[ZERO_BYTES];
static VkResult buffer(VkDevice d,const VkBufferCreateInfo *ci,const VkAllocationCallbacks *a,VkBuffer *b) {
   assert(ci->size==ZERO_BYTES); *b=(VkBuffer)(uintptr_t)42; return VK_SUCCESS;
}
static void req(VkDevice d,VkBuffer b,VkMemoryRequirements *r) {
   *r=(VkMemoryRequirements){.memoryTypeBits=1,.size=ZERO_BYTES};
}
static VkResult alloc(VkDevice d,const VkMemoryAllocateInfo *a,const VkAllocationCallbacks *c,VkDeviceMemory *m) {
   *m=(VkDeviceMemory)(uintptr_t)1;return VK_SUCCESS;
}
static VkResult bind_one(VkDevice d,VkBuffer b,VkDeviceMemory m,VkDeviceSize o) {return VK_SUCCESS;}
static VkResult map(VkDevice d,VkDeviceMemory m,VkDeviceSize o,VkDeviceSize n,VkMemoryMapFlags f,void **p) {
   *p=storage; return VK_SUCCESS;
}
static void unmap(VkDevice d,VkDeviceMemory m) {}
static int cleanups;
static void free_buf(VkDevice d,VkBuffer b,const VkAllocationCallbacks *a) {cleanups++;}
static void free_mem(VkDevice d,VkDeviceMemory m,const VkAllocationCallbacks *a) {cleanups++;}
int main(void) {
   VkDriverId q=VK_DRIVER_ID_QUALCOMM_PROPRIETARY;
   for (unsigned native=0;native<4;native++)
      for (unsigned flags=0;flags<4;flags++)
         assert(modes(VK_API_VERSION_1_3,q,"DXVK",native,flags&1,flags&2)==(flags&~native));
   assert(!modes(VK_API_VERSION_1_4,q,"DXVK",0,1,1));
   assert(!modes(VK_API_VERSION_1_3,VK_DRIVER_ID_MESA_TURNIP,"DXVK",0,1,1));
   assert(!modes(VK_API_VERSION_1_3,q,"other",0,1,1));
   assert(modes(VK_API_VERSION_1_3,q,"vkd3d-proton",0,1,1)==3);
   struct physical p={0};
   struct wrapper_device d={.physical=&p};
   VkDevice dev=(VkDevice)&d;
   struct wrapper_command_buffer w={.device=&d};
   VkCommandBuffer cb=(VkCommandBuffer)&w;
   struct vk_device_dispatch_table *t=&d.vk.dispatch_table;
   d.dispatch_table=(struct vk_device_dispatch_table){
      .CmdPushConstants=constants,.CmdPushDescriptorSet=push,.CmdPushDescriptorSetWithTemplate=push_t,
      .CmdSetDescriptorBufferOffsetsEXT=offsets,.CmdBindDescriptorBufferEmbeddedSamplersEXT=samplers,
      .GetImageSubresourceLayout=layout,
      .CmdBindIndexBuffer=idx,.CmdBindIndexBuffer2=idx2,.CmdDrawIndexed=draw,
      .CmdBindDescriptorSets=sets,.BindImageMemory2=image_bind,.DestroyShaderModule=destroy,
      .CreateBuffer=buffer,.GetBufferMemoryRequirements=req,.AllocateMemory=alloc,
      .BindBufferMemory=bind_one,.MapMemory=map,.UnmapMemory=unmap,
      .DestroyBuffer=free_buf,.FreeMemory=free_mem};
   wrapper_BindBufferMemory2=bind;wrapper_CreateShaderModule=module;
   wrapper_CreateComputePipelines=compute;
   d.vk.enabled_extensions.KHR_maintenance5=d.vk.enabled_extensions.KHR_maintenance6=true;
   t->CmdBindIndexBuffer2=idx2;
   assert(!wrapper_maintenance_init(&d) && t->CmdBindIndexBuffer2==idx2);
   p.emulate_m6=true;
   d.vk.enabled_features.maintenance6=true;
   d.vk.enabled_extensions.KHR_push_descriptor=true;
   d.vk.enabled_extensions.EXT_descriptor_buffer=true;
   p.memory_properties.memoryTypeCount=1;
   p.memory_properties.memoryTypes[0].propertyFlags=VK_MEMORY_PROPERTY_HOST_COHERENT_BIT|
      VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT;
   memset(storage,1,sizeof(storage));
   assert(!wrapper_maintenance_init(&d) && !storage[0] && !storage[ZERO_BYTES-1]);
   t->CmdBindIndexBuffer2(cb,VK_NULL_HANDLE,0,VK_WHOLE_SIZE,VK_INDEX_TYPE_UINT32);
   assert(native_calls==1 && last_buffer==d.zero_indices);
   t->CmdDrawIndexed(cb,6,1,987,0,0);
   assert(draw_first==0 && draw_count==6);
   wrapper_maintenance_finish(&d);
   assert(cleanups==2);
   d.zero_memory=NULL;d.zero_indices=NULL;
   p.emulate_m5=true;
   assert(!wrapper_maintenance_init(&d));
   t->CmdBindIndexBuffer2(cb,(VkBuffer)(uintptr_t)2,0,10,VK_INDEX_TYPE_UINT16);
   t->CmdDrawIndexed(cb,10,1,3,0,0);
   assert(draw_count==2 && draw_first==3 && native_calls==1);
   t->CmdDrawIndexed(cb,UINT32_MAX,1,UINT32_MAX,0,0);
   assert(draws==2);
   t->CmdBindIndexBuffer(cb,(VkBuffer)(uintptr_t)2,0,VK_INDEX_TYPE_UINT32);
   t->CmdDrawIndexed(cb,11,1,9,0,0);
   assert(draw_count==11 && draw_first==9);
   VkResult results[3];
   VkBindMemoryStatus st[3];
   VkBindBufferMemoryInfo bi[3]={0};
   VkBindImageMemoryInfo ii[3]={0};
   for (int i=0;i<3;i++) {
      st[i]=(VkBindMemoryStatus){.sType=VK_STRUCTURE_TYPE_BIND_MEMORY_STATUS,.pResult=&results[i]};
      bi[i].pNext=ii[i].pNext=&st[i];
   }
   assert(t->BindBufferMemory2(dev,3,bi)==VK_ERROR_OUT_OF_DEVICE_MEMORY);
   assert(!results[0] && results[1]==VK_ERROR_OUT_OF_DEVICE_MEMORY && !results[2]);
   assert(t->BindImageMemory2(dev,3,ii)==VK_ERROR_OUT_OF_DEVICE_MEMORY);
   assert(results[0]==VK_ERROR_OUT_OF_DEVICE_MEMORY && !results[1] && !results[2]);
   uint32_t off=42;
   VkBindDescriptorSetsInfo sets_info={.stageFlags=VK_SHADER_STAGE_VERTEX_BIT|VK_SHADER_STAGE_COMPUTE_BIT,
      .firstSet=3,.descriptorSetCount=1,.dynamicOffsetCount=1,.pDynamicOffsets=&off};
   t->CmdBindDescriptorSets2(cb,&sets_info);
   assert(set_calls==3);
   VkPushConstantsInfo pc={.stageFlags=VK_SHADER_STAGE_COMPUTE_BIT,.offset=8,.size=4,.pValues=&off};
   t->CmdPushConstants2(cb,&pc);
   VkPushDescriptorSetInfo push_info={.stageFlags=VK_SHADER_STAGE_FRAGMENT_BIT,.set=1};
   t->CmdPushDescriptorSet2(cb,&push_info);
   VkPushDescriptorSetWithTemplateInfo template_info={.set=2,.pData=&off};
   t->CmdPushDescriptorSetWithTemplate2(cb,&template_info);
   VkDeviceSize offset=128;
   VkSetDescriptorBufferOffsetsInfoEXT oi={.stageFlags=VK_SHADER_STAGE_ALL,
      .firstSet=2,.setCount=1,.pBufferIndices=&off,.pOffsets=&offset};
   t->CmdSetDescriptorBufferOffsets2EXT(cb,&oi);
   VkBindDescriptorBufferEmbeddedSamplersInfoEXT si={.stageFlags=VK_SHADER_STAGE_ALL,.set=3};
   t->CmdBindDescriptorBufferEmbeddedSamplers2EXT(cb,&si);
   assert(constants_calls==1 && pushes==1 && pushes_t==1 && offsets_calls==2 && samplers_calls==2);
   VkImageSubresource2 sub={.imageSubresource.mipLevel=2};
   VkSubresourceLayout2 out_layout={.sType=VK_STRUCTURE_TYPE_SUBRESOURCE_LAYOUT_2};
   t->GetImageSubresourceLayout2(dev,NULL,&sub,&out_layout);
   assert(layouts==1 && out_layout.subresourceLayout.rowPitch==1024);
   VkExtent2D extent;
   t->GetRenderingAreaGranularity(dev,NULL,&extent);
   assert(extent.width==1 && extent.height==1);
   VkBufferUsageFlags2CreateInfo usage={.sType=VK_STRUCTURE_TYPE_BUFFER_USAGE_FLAGS_2_CREATE_INFO,.usage=16};
   VkExternalMemoryBufferCreateInfo ext={.sType=VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_BUFFER_CREATE_INFO,
      .pNext=&usage};
   const void *chain=&ext;
   struct scratch *list=NULL;
   VkBufferUsageFlags flags=0;
   assert(!lower_usage(&list,&chain,&flags) && flags==16 && chain!=&ext);
   assert(!((VkBaseInStructure *)chain)->pNext && ext.pNext==&usage);
   release_copies(&d,list);
   VkPipelineCreateFlags2CreateInfo flags2={.sType=VK_STRUCTURE_TYPE_PIPELINE_CREATE_FLAGS_2_CREATE_INFO,.flags=2};
   VkShaderModuleCreateInfo sm={.sType=VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
   VkComputePipelineCreateInfo ci[2]={{.pNext=&flags2,.stage={.pNext=&sm}},{0}};
   VkPipeline out[2];
   assert(!t->CreateComputePipelines(dev,NULL,1,ci,NULL,out));
   assert(created==1 && destroyed==1 && !ci[0].stage.module && ci[0].stage.pNext==&sm);
   VkPipelineCreateFlags2CreateInfo high=flags2;
   high.flags=1ull<<42;ci[1].pNext=&high;
   assert(t->CreateComputePipelines(dev,NULL,2,ci,NULL,out)==VK_ERROR_FEATURE_NOT_PRESENT);
   assert(created==2 && destroyed==2 && !out[0] && !out[1]);
   wrapper_maintenance_finish(&d);
   puts("PASS: feature selection, dispatch, index ranges, memory status, descriptors, flags and inline shaders");
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / 'verify'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Werror',
                        *(['-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-no-pie']
                          if os.environ.get('SANITIZE') == '1' else []),
                        '-I'+str(root / 'include'), '-x', 'c', '-', '-o', exe],
                       input=code, text=True, check=True)
        subprocess.run([exe], check=True)


if __name__ == '__main__':
    test_maintenance()
