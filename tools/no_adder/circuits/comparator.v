// Highest-differing-bit comparator (DR-0001 CMP): must pass.
module comparator (input wire [7:0] a, input wire [7:0] b,
                   output wire eq, output wire lt);
    wire [7:0] diff = a ^ b;
    wire [7:0] same_above = {1'b1,        ~diff[7],    ~|diff[7:6],
                             ~|diff[7:5], ~|diff[7:4], ~|diff[7:3],
                             ~|diff[7:2], ~|diff[7:1]};
    assign eq = ~|diff;
    assign lt = |(same_above & diff & b);
endmodule
