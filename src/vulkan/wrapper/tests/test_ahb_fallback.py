#!/usr/bin/env python3
"""Host test for the actual Android WSI code with mock Vulkan/X11 callbacks."""
from pathlib import Path
import os
import subprocess
import tempfile

root = Path(__file__).resolve().parents[4]
src = root / 'src/vulkan'
wsi = src / 'wsi'


def section(file, start, end):
    text = file.read_text()
    pos = text.index(start)
    return text[pos:text.index(end, pos)]


def test_wrapper():
    android = (wsi / 'wsi_common_android.c').read_text()
    android = android[android.index('#define WSI_AHB_FORMAT'):]
    retry = section(wsi / 'wsi_common_x11.c', 'static VkResult\nx11_init_ahb_images',
                    '\n#endif')
    params = section(wsi / 'wsi_common_private.h', 'struct wsi_android_image_params {', '};') + '};'
    memory = section(src / 'wrapper/wrapper_device_memory.c',
                     'static VkExternalMemoryHandleTypeFlags\ndedicated_handle_types',
                     'static VkResult\nwrapper_allocate_memory(')
    create = section(wsi / 'wsi_common.c', 'VkResult\nwsi_create_image(', '\n/**')
    code = r"""
#include <assert.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <vulkan/vulkan_core.h>
#include <vulkan/vulkan_android.h>
#include <android/hardware_buffer.h>
#define mesa_logw(...) ((void)0)
#define mesa_logi(...) ((void)0)
#define mesa_loge(...) ((void)0)
#define vk_zalloc(a,n,b,c) calloc(1,n)
enum wsi_swapchain_blit_type {WSI_SWAPCHAIN_NO_BLIT, WSI_SWAPCHAIN_IMAGE_BLIT};
enum { WSI_IMAGE_TYPE_ANDROID };
struct wsi_base_image_params {int image_type;};
struct wrapper_device {void *external_images, *external_buffers;};
static void *_mesa_hash_table_u64_search(void *t, uint64_t k) {return k==42?t:NULL;}
struct wsi_device {
   bool needs_blit, android_auto_blit, android_ahb_ubwc, android_log_swapchain;
   bool force_bgra8_unorm_first;
   uint64_t queue_supports_blit;
   VkPhysicalDevice pdevice;
   VkPhysicalDeviceMemoryProperties memory_props;
   PFN_vkGetAndroidHardwareBufferPropertiesANDROID GetAndroidHardwareBufferPropertiesANDROID;
   PFN_vkGetPhysicalDeviceImageFormatProperties2 GetPhysicalDeviceImageFormatProperties2;
   PFN_vkGetPhysicalDeviceFormatProperties GetPhysicalDeviceFormatProperties;
   PFN_vkCmdBlitImage CmdBlitImage;
   PFN_vkCreateImage CreateImage;
   PFN_vkDestroyImage DestroyImage;
   PFN_vkAllocateMemory AllocateMemory;
   PFN_vkBindImageMemory BindImageMemory;
   PFN_vkGetImageMemoryRequirements GetImageMemoryRequirements;
};
struct wsi_image {
   int dma_buf_fd;
   struct {int fd;} explicit_sync[1];
   VkImage image; VkDeviceMemory memory;
   struct {VkImage image; VkDeviceMemory memory;} blit;
   AHardwareBuffer *ahardware_buffer;
   unsigned num_planes, drm_modifier;
};
struct wsi_swapchain;
struct wsi_image_info {
   VkImageCreateInfo create; int image_type;
   bool explicit_sync;
   VkResult (*finish_create)(const struct wsi_swapchain *,const struct wsi_image_info *,struct wsi_image *);
   AHardwareBuffer_Desc ahardware_buffer_desc;
   VkResult (*create_mem)(const struct wsi_swapchain *,const struct wsi_image_info *,struct wsi_image *);
};
struct wsi_swapchain {
   const struct wsi_device *wsi; VkDevice device; VkAllocationCallbacks alloc;
   struct {enum wsi_swapchain_blit_type type;} blit;
   struct wsi_image_info image_info; unsigned image_count;
};
struct x11_swapchain {struct wsi_swapchain base; struct {struct wsi_image base;} images[3];};
static unsigned wsi_select_device_memory_type(const struct wsi_device *w,unsigned b){return 0;}
static void wsi_configure_image_blit_image(const struct wsi_swapchain *c,struct wsi_image_info *i){}
static void wsi_destroy_image_info(const struct wsi_swapchain *c,struct wsi_image_info *i){
   i->ahardware_buffer_desc=(AHardwareBuffer_Desc){0};
}
static VkResult wsi_configure_image(const struct wsi_swapchain *c,
   const VkSwapchainCreateInfoKHR *s,unsigned handles,struct wsi_image_info *i) {
   i->create=(VkImageCreateInfo){.format=s->imageFormat,.imageType=VK_IMAGE_TYPE_2D,
      .extent={s->imageExtent.width,s->imageExtent.height,1},.arrayLayers=1,
      .usage=s->imageUsage,.samples=VK_SAMPLE_COUNT_1_BIT,.flags=VK_IMAGE_CREATE_ALIAS_BIT};
   return VK_SUCCESS;
}
""" + params + memory + android + r"""
static int live, probes, attempts, importable, failures;
static VkResult failure;
static char modes[8];
static VkResult props(VkDevice d,const struct AHardwareBuffer *a,VkAndroidHardwareBufferPropertiesANDROID *p){
   ((VkAndroidHardwareBufferFormatPropertiesANDROID*)p->pNext)->externalFormat=1;
   p->allocationSize=4096;p->memoryTypeBits=1;return VK_SUCCESS;
}
static VkResult query(VkPhysicalDevice d,const VkPhysicalDeviceImageFormatInfo2 *q,
                      VkImageFormatProperties2 *out) {
   probes++;
   assert(q->format==VK_FORMAT_R8G8B8A8_UNORM && q->usage==VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT);
   assert(((VkPhysicalDeviceExternalImageFormatInfo *)q->pNext)->handleType==
          VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID);
   out->imageFormatProperties=(VkImageFormatProperties){
      .maxExtent={4096,4096,1},.maxArrayLayers=1,.sampleCounts=1};
   if(importable)
      ((VkExternalImageFormatProperties *)out->pNext)->externalMemoryProperties.externalMemoryFeatures=
         VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT;
   return VK_SUCCESS;
}
static VkResult wsi_swapchain_init(const struct wsi_device *w,struct wsi_swapchain *c,
   VkDevice d,const VkSwapchainCreateInfoKHR *s,const struct wsi_base_image_params *p,
   const VkAllocationCallbacks *a) {
   assert(!live && attempts<6);
   *c=(struct wsi_swapchain){.wsi=w};
   c->blit.type=wsi_get_android_blit_type(w,p,d);
   VkResult r=wsi_configure_android_image(c,s,p,&c->image_info);
   AHardwareBuffer_Desc *desc=&c->image_info.ahardware_buffer_desc;
   if(!r) assert(desc->width==s->imageExtent.width && desc->height==s->imageExtent.height);
   modes[attempts++]=r?'P':c->blit.type?'B':(desc->usage&AHARDWAREBUFFER_USAGE_VENDOR_0)?'U':'D';
   if(r)wsi_destroy_image_info(c,&c->image_info);
   return r;
}
static void wsi_swapchain_finish(struct wsi_swapchain *c){
   assert(!live);wsi_destroy_image_info(c,&c->image_info);
}
static VkResult wsi_create_image(struct wsi_swapchain *c,struct wsi_image_info *i,struct wsi_image *img){
   if(live==1 && attempts<=failures)return failure;
   assert(!img->image);img->image=(VkImage)(uintptr_t)1;live++;return VK_SUCCESS;
}
static void wsi_destroy_image(struct wsi_swapchain *c,struct wsi_image *i){
   assert(i->image);i->image=NULL;live--;
}
""" + retry + r"""
static void run(const char *expected,int auto_blit,int force,int ubwc,int can_import,
                int fail_count,VkResult err,VkResult expected_result,unsigned width){
   struct x11_swapchain chain={0};
   struct wsi_device w={.android_auto_blit=auto_blit,.needs_blit=force,
      .android_ahb_ubwc=ubwc,.queue_supports_blit=1,
      .GetPhysicalDeviceImageFormatProperties2=query,.GetAndroidHardwareBufferPropertiesANDROID=props};
   VkSwapchainCreateInfoKHR s={.imageFormat=VK_FORMAT_R8G8B8A8_UNORM,.imageExtent={width,720},
      .imageUsage=VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT,.imageArrayLayers=1};
   memset(modes,0,sizeof(modes));attempts=probes=0;failures=fail_count;failure=err;importable=can_import;
   VkResult r=x11_init_ahb_images(&chain,&w,NULL,&s,NULL,3);
   assert(r==expected_result && !strcmp(modes,expected));
   if(!auto_blit || force)assert(!probes);
   if(!r){
      assert(live==3);
      for(int i=0;i<3;i++)wsi_destroy_image(&chain.base,&chain.images[i].base);
      wsi_swapchain_finish(&chain.base);
   }
   assert(!live);
}
#define VK_WSI_ANDROID_AHB 1
#define WSI_ES_COUNT 1
#define wsi_create_image real_create_image
#define wsi_destroy_image mock_destroy_image
static int buffers, images, imports, binds;
static void mock_destroy_image(const struct wsi_swapchain *c,struct wsi_image *img){
   if(img->ahardware_buffer)buffers--;
}
int AHardwareBuffer_allocate(const AHardwareBuffer_Desc *d,AHardwareBuffer **out){
   buffers++;*out=(AHardwareBuffer *)(uintptr_t)1;return 0;
}
static VkResult create_image(VkDevice d,const VkImageCreateInfo *i,
                             const VkAllocationCallbacks *a,VkImage *out){
   assert(!(i->flags & VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT));
   images++;*out=(VkImage)(uintptr_t)42;return VK_SUCCESS;
}
static VkResult allocate(VkDevice d,const VkMemoryAllocateInfo *i,
                         const VkAllocationCallbacks *a,VkDeviceMemory *out){
   const VkImportAndroidHardwareBufferInfoANDROID *imp=i->pNext;
   const VkMemoryDedicatedAllocateInfo *ded=imp->pNext;
   assert(imp->buffer && ded->image==(VkImage)(uintptr_t)42 && i->allocationSize==4096);
   imports++;*out=(VkDeviceMemory)(uintptr_t)2;return VK_SUCCESS;
}
static VkResult bind(VkDevice d,VkImage img,VkDeviceMemory m,VkDeviceSize offset){
   assert(img && m);binds++;return VK_SUCCESS;
}
""" + create + r"""
int main(void){
   VkResult oom=VK_ERROR_OUT_OF_DEVICE_MEMORY;
   run("D",1,0,0,1,0,0,0,1280);
   run("U",1,0,1,1,0,0,0,1280);
   run("UD",1,0,1,1,1,oom,0,1280);
   run("UDB",1,0,1,1,2,oom,0,1280);
   run("PB",1,0,1,0,0,0,0,1280);
   run("PB",1,0,0,1,0,0,0,5000);
   run("D",0,0,0,0,1,oom,oom,1280);
   run("UD",0,0,1,1,1,oom,0,1280);
   run("B",1,1,1,0,0,0,0,1280);
   run("DB",1,0,0,1,2,oom,oom,1280);
   run("U",1,0,1,1,1,VK_ERROR_DEVICE_LOST,VK_ERROR_DEVICE_LOST,1280);
   run("D",1,0,0,1,1,VK_ERROR_OUT_OF_HOST_MEMORY,VK_ERROR_OUT_OF_HOST_MEMORY,1280);
   struct wrapper_device d={.external_images=(void*)1,.external_buffers=(void*)2};
   VkMemoryDedicatedAllocateInfo info={.image=(VkImage)(uintptr_t)42};
   assert(dedicated_handle_types(&d,NULL)==UINT32_MAX);
   assert(dedicated_handle_types(&d,&info)==1);
   info.image=NULL;info.buffer=(VkBuffer)(uintptr_t)42;
   assert(dedicated_handle_types(&d,&info)==2);
   info.buffer=(VkBuffer)(uintptr_t)7;
   assert(dedicated_handle_types(&d,&info)==0);
   struct wsi_device w={.GetAndroidHardwareBufferPropertiesANDROID=props};
   struct wsi_swapchain c={.wsi=&w};
   struct wsi_image image={0};
   VkAndroidHardwareBufferPropertiesANDROID ap;
   VkAndroidHardwareBufferFormatPropertiesANDROID fp;
   assert(wsi_get_ahardware_buffer_properties(&c,&image,&ap,&fp)==VK_ERROR_INVALID_EXTERNAL_HANDLE);
   w.memory_props.memoryTypeCount=1;
   w.memory_props.memoryTypes[0].propertyFlags=VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
   assert(wsi_get_ahardware_buffer_properties(&c,&image,&ap,&fp)==VK_SUCCESS);
   w.CreateImage=create_image;w.AllocateMemory=allocate;w.BindImageMemory=bind;
   c.image_info.create.flags=VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT;
   c.image_info.image_type=WSI_IMAGE_TYPE_ANDROID;
   c.image_info.create_mem=wsi_create_ahardware_buffer_image_mem;
   assert(real_create_image(&c,&c.image_info,&image)==VK_SUCCESS);
   assert(buffers==1 && images==1 && imports==1 && binds==1);
   mock_destroy_image(&c,&image);
   w.memory_props.memoryTypeCount=0;
   assert(real_create_image(&c,&c.image_info,&image)==VK_ERROR_INVALID_EXTERNAL_HANDLE);
   assert(!buffers && images==1 && imports==1 && binds==1);
   puts("PASS: single direct image, failed import cleanup, 12 swapchain cases, 4 dedicated memory checks, 2 AHB memory checks");
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / 'check'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-Wall', '-Werror',
                        '-D_Nonnull=', '-D_Nullable=', '-I'+str(root / 'include'),
                        '-I'+str(root / 'include/android_stub'), '-x', 'c', '-',
                        '-o', str(exe)], input=code, text=True, check=True)
        subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    test_wrapper()
