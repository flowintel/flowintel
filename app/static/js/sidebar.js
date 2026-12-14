(function($) {
  "use strict"; // Start of use strict

  // Toggle the side navigation
  $(document).ready(function() {
    $("#sidebarToggle, #sidebarToggleTop").on('click', function(e) {
      // phone: the menu is a drawer over the page, its desktop state is left alone
      if (this.id === 'sidebarToggleTop' && window.innerWidth < 768) {
        $("body").toggleClass("fi-menu-open");
        return;
      }
      
      $("body").toggleClass("sidebar-toggled");
      $(".sidebar").toggleClass("toggled");
      if ($(".sidebar").hasClass("toggled")) {
        $('.sidebar .collapse').collapse('hide');
      };
      
      if(localStorage.getItem("sidebar-toggle") === null){
        localStorage.setItem("sidebar-toggle", 'false')
      }else{
        const current = localStorage.getItem("sidebar-toggle") === "true";
        localStorage.setItem("sidebar-toggle", String(!current))
      }
    });
    resize()

    if(localStorage.getItem("sidebar-toggle") === 'false'){
      $("body").toggleClass("sidebar-toggled");
      $(".sidebar").toggleClass("toggled");
      if ($(".sidebar").hasClass("toggled")) {
        $('.sidebar .collapse').collapse('hide');
      };
    }
  })

  // phone drawer: closed by its backdrop, by Escape, by a link and when the window grows
  $(document).ready(function() {
    $('<div class="fi-menu-backdrop" aria-hidden="true"></div>').appendTo('body').on('click', function() { $("body").removeClass("fi-menu-open") });
    $(document).on('keydown', function(e) { if (e.key === 'Escape') $("body").removeClass("fi-menu-open") });
    $('.sidebar').on('click', 'a[href]:not([data-bs-toggle])', function() { $("body").removeClass("fi-menu-open") });
  })

  // Close any open menu accordions when window is resized below 768px
  $(window).resize(function() {
    resize()
  });

  function resize() {  
    if ($(window).width() >= 768) $("body").removeClass("fi-menu-open");
    if ($(window).width() < 768) {
      $('.sidebar .collapse').collapse('hide');
    };
    
    // Toggle the side navigation when window is resized below 480px
    if ($(window).width() < 480 && !$(".sidebar").hasClass("toggled")) {
      $("body").addClass("sidebar-toggled");
      $(".sidebar").addClass("toggled");
      $('.sidebar .collapse').collapse('hide');
    };
  }

  // Prevent the content wrapper from scrolling when the fixed side navigation hovered over
  $('body.fixed-nav .sidebar').on('mousewheel DOMMouseScroll wheel', function(e) {
    if ($(window).width() > 768) {
      var e0 = e.originalEvent,
        delta = e0.wheelDelta || -e0.detail;
      this.scrollTop += (delta < 0 ? 1 : -1) * 30;
      e.preventDefault();
    }
  });

  // Scroll to top button appear
  $(document).on('scroll', function() {
    var scrollDistance = $(this).scrollTop();
    if (scrollDistance > 100) {
      $('.scroll-to-top').fadeIn();
    } else {
      $('.scroll-to-top').fadeOut();
    }
  });

  // Smooth scrolling using jQuery easing
  $(document).on('click', 'a.scroll-to-top', function(e) {
    var $anchor = $(this);
    $('html, body').stop().animate({
      scrollTop: ($($anchor.attr('href')).offset().top)
    }, 1000, 'easeInOutExpo');
    e.preventDefault();
  });

})(jQuery); // End of use strict
