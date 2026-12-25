// Top level of the Adderless control processor (issue #66).
//
// The port list is exactly DR-0003's signal table plus clock and reset
// (tools/check_rtl.py checks it). The core keeps the data bus as separate
// output, output-enable and input signals so a testbench can see the CPU
// driver's enable (DR-0003, "Bus ownership and timing"); the tri-state
// resolution happens only here.
//
// rst_n is active low, asynchronous assert. Release it away from the
// rising clock edge.

`timescale 1ns/1ps
`default_nettype none

module adderless_cpu (
    input  wire        clk,
    input  wire        rst_n,
    output wire [10:0] prog_addr,
    input  wire [7:0]  prog_data,
    output wire [7:0]  strobe,
    output wire [7:0]  select,
    inout  wire [7:0]  data,
    input  wire        irq,
    output wire        ack,
    output wire        halt
);

    wire [7:0] data_o;
    wire       data_oe;

    assign data = data_oe ? data_o : 8'bzzzzzzzz;

    adderless_core u_core (
        .clk       (clk),
        .rst_n     (rst_n),
        .prog_addr (prog_addr),
        .prog_data (prog_data),
        .strobe    (strobe),
        .select    (select),
        .data_i    (data),
        .data_o    (data_o),
        .data_oe   (data_oe),
        .irq       (irq),
        .ack       (ack),
        .halt      (halt)
    );

endmodule

`default_nettype wire
